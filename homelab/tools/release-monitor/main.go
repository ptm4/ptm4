// release-monitor polls one web page for a release announcement matching a
// keyword. When something new matches, it pushes an ntfy notification with the
// post URL and every download / magnet link it can find, downloads any direct
// file links into OUTPUT_DIR, and exits. Standard library only.
//
// Configuration is entirely through environment variables; see config.example.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"html"
	"io"
	"math/rand"
	"mime"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
	"unicode"
)

const version = "1.0.0"

// ---------------------------------------------------------------- logging

func logf(format string, args ...any) {
	fmt.Fprintf(os.Stdout, "%s %s\n", time.Now().Format(time.RFC3339), fmt.Sprintf(format, args...))
}

// ---------------------------------------------------------------- config

type config struct {
	target         *url.URL
	keyword        string
	ntfyServer     string
	ntfyTopic      string
	ntfyToken      string
	ntfyPriority   int
	outputDir      string
	stateDir       string
	interval       time.Duration
	ignoreExisting bool
	followPost     bool
	autoDownload   bool
	startupNotify  bool
	maxFiles       int
	maxSize        int64
	stallTimeout   time.Duration
	vpnInterface   string
	userAgent      string
	extensions     []string
}

const defaultExtensions = ".7z,.zip,.rar,.iso,.exe,.msi,.bin,.tar,.gz,.tgz,.xz,.zst,.bz2,.torrent,.dmg,.pkg,.apk,.deb,.rpm,.appimage"

var topicRe = regexp.MustCompile(`^[-_A-Za-z0-9]{1,64}$`)

func env(key, def string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return def
}

func loadConfig() (*config, error) {
	var problems []string
	bad := func(f string, a ...any) { problems = append(problems, fmt.Sprintf(f, a...)) }
	envBool := func(key string, def bool) bool {
		v := env(key, "")
		if v == "" {
			return def
		}
		b, err := strconv.ParseBool(v)
		if err != nil {
			bad("%s must be true or false, got %q", key, v)
		}
		return b
	}
	isHTTPURL := func(u *url.URL, err error) bool {
		return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Host != ""
	}

	c := &config{}
	if raw := env("TARGET_URL", ""); raw == "" {
		bad("TARGET_URL is required")
	} else if u, err := url.Parse(raw); !isHTTPURL(u, err) {
		bad("TARGET_URL must be an absolute http(s) URL, got %q", raw)
	} else {
		c.target = u
	}

	c.keyword = env("SEARCH_KEYWORD", "")
	if normalize(c.keyword) == "" {
		bad("SEARCH_KEYWORD is required and must contain letters or digits")
	}

	c.ntfyTopic = env("NTFY_TOPIC", "")
	if !topicRe.MatchString(c.ntfyTopic) {
		bad("NTFY_TOPIC is required: 1-64 characters from A-Z a-z 0-9 _ -")
	}
	c.ntfyServer = strings.TrimRight(env("NTFY_SERVER", "https://ntfy.sh"), "/")
	if u, err := url.Parse(c.ntfyServer); !isHTTPURL(u, err) {
		bad("NTFY_SERVER must be an absolute http(s) URL, got %q", c.ntfyServer)
	}
	c.ntfyToken = env("NTFY_TOKEN", "")
	if p, err := strconv.Atoi(env("NTFY_PRIORITY", "4")); err != nil || p < 1 || p > 5 {
		bad("NTFY_PRIORITY must be 1-5")
	} else {
		c.ntfyPriority = p
	}

	c.outputDir = env("OUTPUT_DIR", "./downloads")
	c.stateDir = env("STATE_DIR", c.outputDir)

	if d, err := time.ParseDuration(env("POLL_INTERVAL", "5m")); err != nil || d < 30*time.Second {
		bad("POLL_INTERVAL must be a duration of at least 30s (e.g. 5m), got %q", env("POLL_INTERVAL", ""))
	} else {
		c.interval = d
	}
	if d, err := time.ParseDuration(env("STALL_TIMEOUT", "2m")); err != nil || d < 10*time.Second {
		bad("STALL_TIMEOUT must be a duration of at least 10s, got %q", env("STALL_TIMEOUT", ""))
	} else {
		c.stallTimeout = d
	}

	c.ignoreExisting = envBool("IGNORE_EXISTING", true)
	c.followPost = envBool("FOLLOW_POST", true)
	c.autoDownload = envBool("AUTO_DOWNLOAD", true)
	c.startupNotify = envBool("STARTUP_NOTIFY", true)

	if n, err := strconv.Atoi(env("MAX_FILES", "20")); err != nil || n < 1 {
		bad("MAX_FILES must be a positive integer")
	} else {
		c.maxFiles = n
	}
	if n, err := parseSize(env("MAX_DOWNLOAD_SIZE", "0")); err != nil {
		bad("MAX_DOWNLOAD_SIZE: %v", err)
	} else {
		c.maxSize = n
	}

	c.vpnInterface = env("VPN_INTERFACE", "")
	c.userAgent = env("USER_AGENT", "Mozilla/5.0 (compatible; release-monitor/"+version+")")
	for _, e := range strings.Split(env("DOWNLOAD_EXTENSIONS", defaultExtensions), ",") {
		e = strings.ToLower(strings.TrimSpace(e))
		if e == "" {
			continue
		}
		if !strings.HasPrefix(e, ".") {
			e = "." + e
		}
		c.extensions = append(c.extensions, e)
	}

	if len(problems) > 0 {
		return nil, errors.New("configuration errors:\n  " + strings.Join(problems, "\n  "))
	}
	return c, nil
}

// parseSize accepts "0", "1048576", "500M", "200G", "1.5T", "200GiB", "200GB" (binary units).
func parseSize(s string) (int64, error) {
	orig := s
	s = strings.ToUpper(strings.TrimSpace(s))
	s = strings.TrimSuffix(s, "IB")
	s = strings.TrimSuffix(s, "B")
	mult := 1.0
	if n := len(s); n > 0 {
		switch s[n-1] {
		case 'K':
			mult = 1 << 10
		case 'M':
			mult = 1 << 20
		case 'G':
			mult = 1 << 30
		case 'T':
			mult = 1 << 40
		}
		if mult > 1 {
			s = s[:n-1]
		}
	}
	v, err := strconv.ParseFloat(strings.TrimSpace(s), 64)
	if err != nil || v < 0 {
		return 0, fmt.Errorf("not a size: %q (use e.g. 0, 500M, 200G)", orig)
	}
	return int64(v * mult), nil
}

// ---------------------------------------------------------------- text helpers

// normalize lowercases and turns every run of non-alphanumerics into one space,
// so "Some Game: Part II" and the slug "some-game-part-ii" compare equal.
func normalize(s string) string {
	var b strings.Builder
	space := true
	for _, r := range strings.ToLower(s) {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(r)
			space = false
		} else if !space {
			b.WriteByte(' ')
			space = true
		}
	}
	return strings.TrimSpace(b.String())
}

// containsWord reports whether normalized kw appears in normalized hay on word boundaries.
func containsWord(hay, kw string) bool {
	return strings.Contains(" "+hay+" ", " "+kw+" ")
}

func countWord(hay, kw string) int {
	return strings.Count(" "+hay+" ", " "+kw+" ")
}

func truncRunes(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	for i := range s {
		if i > maxBytes-3 {
			return s[:i] + "..."
		}
	}
	return s
}

func shortHash(s string) string {
	h := sha256.Sum256([]byte(s))
	return hex.EncodeToString(h[:])[:12]
}

func humanBytes(n int64) string {
	const unit = 1024
	if n < unit {
		return fmt.Sprintf("%d B", n)
	}
	div, exp := int64(unit), 0
	for m := n / unit; m >= unit; m /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f %ciB", float64(n)/float64(div), "KMGTPE"[exp])
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

func jitter(d time.Duration) time.Duration {
	span := int64(d / 10) // +/-10%
	if span <= 0 {
		return d
	}
	return d - time.Duration(span) + time.Duration(rand.Int63n(2*span))
}

// ---------------------------------------------------------------- HTML parsing (regex, stdlib only)

var (
	reTitle     = regexp.MustCompile(`(?is)<title[^>]*>(.*?)</title\s*>`)
	reComment   = regexp.MustCompile(`(?s)<!--.*?-->`)
	reNonText   = regexp.MustCompile(`(?is)<(script|style|noscript|template|svg)\b.*?</(script|style|noscript|template|svg)\s*>`)
	reTag       = regexp.MustCompile(`(?s)<[^>]*>`)
	reSpace     = regexp.MustCompile(`\s+`)
	reBaseTag   = regexp.MustCompile(`(?is)<base\b([^>]*)>`)
	reAnchor    = regexp.MustCompile(`(?is)<a\b([^>]*)>(.*?)</a\s*>`)
	reHref      = regexp.MustCompile(`(?is)(?:^|\s)href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))`)
	reTitleAttr = regexp.MustCompile(`(?is)(?:^|\s)title\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))`)
	reMagnet    = regexp.MustCompile(`magnet:\?[^\s"'<>]+`)
	rePartNum   = regexp.MustCompile(`\.(\d{3}|r\d{2})$`) // split archives: .001, .r00
	reCRange    = regexp.MustCompile(`(?i)^bytes\s+(?:(\d+)-\d+|\*)/(\d+|\*)$`)
)

type link struct {
	URL   string `json:"url"`
	Text  string `json:"text,omitempty"`
	match string // normalized text + title attr + URL path, used for keyword matching
}

type page struct {
	url     *url.URL
	title   string
	text    string // normalized visible text
	links   []link
	magnets []string
	size    int
}

func cleanText(s string) string {
	s = reTag.ReplaceAllString(s, " ")
	s = html.UnescapeString(s)
	return strings.TrimSpace(reSpace.ReplaceAllString(s, " "))
}

func attrValue(re *regexp.Regexp, attrs string) string {
	m := re.FindStringSubmatch(attrs)
	if m == nil {
		return ""
	}
	for _, v := range m[1:] {
		if v != "" {
			return strings.TrimSpace(html.UnescapeString(v))
		}
	}
	return ""
}

func parsePage(final *url.URL, raw string) *page {
	p := &page{url: final, size: len(raw)}
	base := final
	if m := reBaseTag.FindStringSubmatch(raw); m != nil {
		if h := attrValue(reHref, m[1]); h != "" {
			if b, err := final.Parse(h); err == nil {
				base = b
			}
		}
	}
	if m := reTitle.FindStringSubmatch(raw); m != nil {
		p.title = cleanText(m[1])
	}
	noComments := reComment.ReplaceAllString(raw, " ")
	p.text = normalize(cleanText(reNonText.ReplaceAllString(noComments, " ")))

	seenMag := map[string]bool{}
	addMagnet := func(m string) {
		if !seenMag[m] {
			seenMag[m] = true
			p.magnets = append(p.magnets, m)
		}
	}
	seenLink := map[string]bool{}
	for _, m := range reAnchor.FindAllStringSubmatch(noComments, -1) {
		href := attrValue(reHref, m[1])
		low := strings.ToLower(href)
		switch {
		case href == "", strings.HasPrefix(href, "#"), strings.HasPrefix(low, "javascript:"), strings.HasPrefix(low, "mailto:"):
			continue
		case strings.HasPrefix(low, "magnet:"):
			addMagnet(href)
			continue
		}
		u, err := base.Parse(href)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") {
			continue
		}
		u.Fragment = ""
		key := u.String()
		if seenLink[key] {
			continue
		}
		seenLink[key] = true
		ttl := attrValue(reTitleAttr, m[1])
		text := cleanText(m[2])
		if text == "" {
			text = ttl
		}
		p.links = append(p.links, link{URL: key, Text: text, match: normalize(text + " " + ttl + " " + u.Path)})
	}
	// Magnets that appear outside <a href> (plain text, data attributes, JSON blobs).
	for _, m := range reMagnet.FindAllString(html.UnescapeString(noComments), -1) {
		addMagnet(m)
	}
	return p
}

// ---------------------------------------------------------------- state (survives restarts)

type dlState struct {
	Name  string `json:"name,omitempty"`
	Done  bool   `json:"done"`
	Size  int64  `json:"size,omitempty"`
	Error string `json:"error,omitempty"`
}

type detection struct {
	Time      time.Time           `json:"time"`
	Reason    string              `json:"reason"`
	PostURL   string              `json:"post_url"`
	PostTitle string              `json:"post_title"`
	Note      string              `json:"note,omitempty"`
	Files     []string            `json:"files,omitempty"`
	Magnets   []string            `json:"magnets,omitempty"`
	Pages     []link              `json:"pages,omitempty"`
	Notified  bool                `json:"notified"`
	Downloads map[string]*dlState `json:"downloads,omitempty"`
}

type state struct {
	Target        string     `json:"target"`
	Keyword       string     `json:"keyword"`
	Created       time.Time  `json:"created"`
	Baselined     bool       `json:"baselined"`
	BaselineTime  time.Time  `json:"baseline_time,omitempty"`
	BaselinePosts []string   `json:"baseline_posts,omitempty"`
	BaselineTitle bool       `json:"baseline_title_match"`
	BaselineCount int        `json:"baseline_text_count"`
	Detection     *detection `json:"detection,omitempty"`
	Completed     bool       `json:"completed"`
}

// ---------------------------------------------------------------- monitor

type monitor struct {
	cfg         *config
	kw          string
	pageClient  *http.Client
	dlClient    *http.Client
	st          *state
	statePath   string
	failures    int
	failAlerted bool
	lastSummary string
}

func newMonitor(cfg *config) *monitor {
	base := http.DefaultTransport.(*http.Transport).Clone() // honours HTTP(S)_PROXY / NO_PROXY
	base.ResponseHeaderTimeout = 60 * time.Second

	dl := base.Clone()
	dl.DisableCompression = true // byte offsets must match the file for Range resumes

	return &monitor{
		cfg:        cfg,
		kw:         normalize(cfg.keyword),
		pageClient: &http.Client{Timeout: 45 * time.Second, Transport: base},
		dlClient:   &http.Client{Transport: dl}, // no overall timeout; the stall watchdog handles hangs
		statePath:  filepath.Join(cfg.stateDir, ".release-monitor-"+shortHash(cfg.target.String()+"\n"+cfg.keyword)+".json"),
	}
}

func (m *monitor) loadState() error {
	m.st = &state{Target: m.cfg.target.String(), Keyword: m.cfg.keyword, Created: time.Now().UTC()}
	b, err := os.ReadFile(m.statePath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var s state
	if err := json.Unmarshal(b, &s); err != nil {
		return fmt.Errorf("state file %s is corrupt (%v); delete it to start over", m.statePath, err)
	}
	if s.Target == m.st.Target && s.Keyword == m.st.Keyword {
		m.st = &s
	}
	return nil
}

func (m *monitor) saveState() {
	b, err := json.MarshalIndent(m.st, "", "  ")
	if err == nil {
		tmp := m.statePath + ".tmp"
		if err = os.WriteFile(tmp, b, 0o600); err == nil {
			err = os.Rename(tmp, m.statePath)
		}
	}
	if err != nil {
		logf("ERROR saving state to %s: %v", m.statePath, err)
	}
}

func vpnUp(name string) (bool, string) {
	ifi, err := net.InterfaceByName(name)
	if err != nil {
		return false, "missing"
	}
	if ifi.Flags&net.FlagUp == 0 {
		return false, "down"
	}
	if addrs, err := ifi.Addrs(); err != nil || len(addrs) == 0 {
		return false, "without an address"
	}
	return true, "up"
}

func (m *monitor) checkVPN() error {
	if m.cfg.vpnInterface == "" {
		return nil
	}
	if ok, why := vpnUp(m.cfg.vpnInterface); !ok {
		return fmt.Errorf("VPN interface %s is %s; refusing to connect", m.cfg.vpnInterface, why)
	}
	return nil
}

func (m *monitor) waitForVPN(ctx context.Context) error {
	if m.cfg.vpnInterface == "" {
		return nil
	}
	var since time.Time
	for {
		err := m.checkVPN()
		if err == nil {
			if !since.IsZero() {
				logf("VPN interface %s is back up", m.cfg.vpnInterface)
			}
			return nil
		}
		if since.IsZero() || time.Since(since) > 5*time.Minute {
			logf("WARN %v; waiting for it", err)
			since = time.Now()
		}
		if err := sleepCtx(ctx, 10*time.Second); err != nil {
			return err
		}
	}
}

// fetchPage GETs one HTML page (max 10 MiB) through the VPN guard.
func (m *monitor) fetchPage(ctx context.Context, u string) (*page, error) {
	if err := m.checkVPN(); err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", m.cfg.userAgent)
	req.Header.Set("Accept", "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8")
	req.Header.Set("Cache-Control", "no-cache")
	resp, err := m.pageClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
		hint := ""
		if (resp.StatusCode == 403 || resp.StatusCode == 503) && strings.Contains(strings.ToLower(resp.Header.Get("Server")), "cloudflare") {
			hint = " (Cloudflare bot check; this tool cannot pass those)"
		}
		return nil, fmt.Errorf("GET %s: HTTP %d%s", u, resp.StatusCode, hint)
	}
	const maxPage = 10 << 20
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxPage))
	if err != nil {
		return nil, fmt.Errorf("GET %s: reading body: %w", u, err)
	}
	return parsePage(resp.Request.URL, string(body)), nil
}

type snapshot struct {
	titleMatch bool
	count      int
	posts      []link
}

func (m *monitor) snapshot(p *page) snapshot {
	s := snapshot{
		titleMatch: containsWord(normalize(p.title), m.kw),
		count:      countWord(p.text, m.kw),
	}
	for _, l := range p.links {
		lu, _ := url.Parse(l.URL)
		if lu != nil && lu.Host == p.url.Host && lu.Path == p.url.Path {
			continue // the page itself / its pagination
		}
		if containsWord(l.match, m.kw) {
			s.posts = append(s.posts, l)
		}
	}
	return s
}

func (m *monitor) decide(p *page, s snapshot) (*link, string) {
	known := make(map[string]bool, len(m.st.BaselinePosts))
	for _, u := range m.st.BaselinePosts {
		known[u] = true
	}
	for _, l := range s.posts {
		if !known[l.URL] {
			l := l
			return &l, "new link matching the keyword"
		}
	}
	self := &link{URL: p.url.String(), Text: p.title}
	if s.titleMatch && !m.st.BaselineTitle {
		return self, "page title now matches the keyword"
	}
	if s.count > m.st.BaselineCount {
		return self, fmt.Sprintf("keyword count in page text rose from %d to %d", m.st.BaselineCount, s.count)
	}
	return nil, ""
}

var downloadWords = []string{"download", "mirror", "torrent", "magnet", "direct link"}

func (m *monitor) isDirectFile(raw string) bool {
	u, err := url.Parse(raw)
	if err != nil {
		return false
	}
	p := strings.ToLower(u.Path)
	for _, e := range m.cfg.extensions {
		if strings.HasSuffix(p, e) {
			return true
		}
	}
	return rePartNum.MatchString(p)
}

func (m *monitor) extractDownloads(p *page, postURL string) (files []string, pages []link) {
	for _, l := range p.links {
		if m.isDirectFile(l.URL) {
			files = append(files, l.URL)
			continue
		}
		if l.URL == postURL || l.URL == p.url.String() {
			continue
		}
		for _, w := range downloadWords {
			if containsWord(l.match, w) || strings.Contains(l.match, w) {
				pages = append(pages, l)
				break
			}
		}
	}
	if len(pages) > 20 {
		pages = pages[:20]
	}
	return files, pages
}

func (m *monitor) pollOnce(ctx context.Context) *detection {
	p, err := m.fetchPage(ctx, m.cfg.target.String())
	if err != nil {
		if ctx.Err() != nil {
			return nil
		}
		m.failures++
		m.lastSummary = "Last poll failed: " + err.Error()
		logf("WARN poll failed (%d in a row): %v", m.failures, err)
		threshold := int(time.Hour / m.cfg.interval)
		if threshold < 3 {
			threshold = 3
		}
		if m.failures >= threshold && !m.failAlerted {
			m.failAlerted = true
			m.notifyBestEffort(ctx, "Release monitor can't check the site",
				fmt.Sprintf("%d polls in a row have failed, so a release could be missed. Still retrying.\n%s\nLast error: %v",
					m.failures, m.cfg.target, err), 3, []string{"warning"}, "")
		}
		return nil
	}
	if m.failAlerted {
		m.notifyBestEffort(ctx, "Release monitor is checking the site again",
			fmt.Sprintf("Recovered after %d failed polls.", m.failures), 2, []string{"white_check_mark"}, "")
	}
	m.failures, m.failAlerted = 0, false

	s := m.snapshot(p)
	m.lastSummary = fmt.Sprintf("Last poll OK: %s, %d links; keyword in title: %v, matching links: %d, text mentions: %d.",
		humanBytes(int64(p.size)), len(p.links), s.titleMatch, len(s.posts), s.count)

	if m.cfg.ignoreExisting && !m.st.Baselined {
		m.st.Baselined, m.st.BaselineTime = true, time.Now().UTC()
		m.st.BaselineTitle, m.st.BaselineCount = s.titleMatch, s.count
		m.st.BaselinePosts = nil
		for _, l := range s.posts {
			m.st.BaselinePosts = append(m.st.BaselinePosts, l.URL)
		}
		m.saveState()
		logf("baseline recorded: %s", m.lastSummary)
		for _, l := range s.posts {
			logf("  already present (ignored): %s  %q", l.URL, l.Text)
		}
		if len(s.posts) > 0 || s.titleMatch || s.count > 0 {
			logf("NOTE the keyword is already on the page; only NEW matches will trigger. Set IGNORE_EXISTING=false to trigger on these.")
		}
		return nil
	}

	post, reason := m.decide(p, s)
	if post == nil {
		logf("poll: nothing new. %s", m.lastSummary)
		return nil
	}
	logf("DETECTED (%s): %s %q", reason, post.URL, post.Text)
	return m.buildDetection(ctx, p, *post, reason)
}

func (m *monitor) buildDetection(ctx context.Context, listing *page, post link, reason string) *detection {
	d := &detection{Time: time.Now().UTC(), Reason: reason, PostURL: post.URL, PostTitle: post.Text}
	src := listing
	if post.URL != listing.url.String() && m.cfg.followPost {
		var err error
		for attempt := 1; attempt <= 3; attempt++ {
			var pp *page
			if pp, err = m.fetchPage(ctx, post.URL); err == nil {
				src = pp
				if d.PostTitle == "" {
					d.PostTitle = pp.title
				}
				break
			}
			logf("WARN opening post page (attempt %d/3): %v", attempt, err)
			if sleepCtx(ctx, 10*time.Second) != nil {
				break
			}
		}
		if err != nil {
			d.Note = "Could not open the post page (" + err.Error() + "); links below are from the listing page."
		}
	}
	if d.PostTitle == "" {
		d.PostTitle = m.cfg.keyword
	}
	d.Files, d.Pages = m.extractDownloads(src, post.URL)
	d.Magnets = src.magnets

	logf("post: %q %s", d.PostTitle, d.PostURL)
	for _, f := range d.Files {
		logf("  direct file: %s", f)
	}
	for _, mg := range d.Magnets {
		logf("  magnet: %s", mg)
	}
	for _, l := range d.Pages {
		logf("  download page: %s  %q", l.URL, l.Text)
	}
	if len(d.Files)+len(d.Magnets)+len(d.Pages) == 0 {
		logf("  no download or magnet links found on %s", src.url)
	}
	return d
}

func (m *monitor) poll(ctx context.Context) (*detection, error) {
	first := true
	for {
		if d := m.pollOnce(ctx); d != nil {
			return d, nil
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if first && m.cfg.startupNotify {
			msg := fmt.Sprintf("Watching %s for %q every %s.\n%s", m.cfg.target, m.cfg.keyword, m.cfg.interval, m.lastSummary)
			if n := len(m.st.BaselinePosts); n > 0 {
				msg += fmt.Sprintf("\nAlready on the page and ignored: %d matching link(s), e.g. %s", n, m.st.BaselinePosts[0])
			}
			if err := m.notify(ctx, "Release monitor started", msg, 2, []string{"eyes"}, ""); err != nil {
				var he *httpError
				if errors.As(err, &he) && he.code >= 400 && he.code < 500 && he.code != 429 {
					return nil, fmt.Errorf("ntfy rejected the startup notification (%v); check NTFY_SERVER, NTFY_TOPIC and NTFY_TOKEN", err)
				}
				logf("WARN startup notification failed: %v (continuing)", err)
			}
		}
		first = false
		if err := sleepCtx(ctx, jitter(m.cfg.interval)); err != nil {
			return nil, err
		}
	}
}

// ---------------------------------------------------------------- ntfy

type httpError struct {
	code int
	body string
}

func (e *httpError) Error() string {
	return fmt.Sprintf("HTTP %d: %s", e.code, strings.TrimSpace(e.body))
}

func (m *monitor) notify(ctx context.Context, title, message string, priority int, tags []string, click string) error {
	payload := map[string]any{
		"topic":    m.cfg.ntfyTopic,
		"title":    truncRunes(title, 250),
		"message":  message,
		"priority": priority,
	}
	if len(tags) > 0 {
		payload["tags"] = tags
	}
	if click != "" {
		payload["click"] = click
		payload["actions"] = []map[string]any{{"action": "view", "label": "Open page", "url": click}}
	}
	body, _ := json.Marshal(payload)

	var lastErr error
	for attempt := 1; attempt <= 5; attempt++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, m.cfg.ntfyServer+"/", bytes.NewReader(body))
		if err != nil {
			return err
		}
		req.Header.Set("Content-Type", "application/json")
		if m.cfg.ntfyToken != "" {
			req.Header.Set("Authorization", "Bearer "+m.cfg.ntfyToken)
		}
		resp, err := m.pageClient.Do(req)
		if err == nil {
			b, _ := io.ReadAll(io.LimitReader(resp.Body, 2048))
			resp.Body.Close()
			if resp.StatusCode/100 == 2 {
				return nil
			}
			err = &httpError{code: resp.StatusCode, body: string(b)}
			if resp.StatusCode >= 400 && resp.StatusCode < 500 && resp.StatusCode != 429 {
				return err // config problem; retrying won't help
			}
		}
		lastErr = err
		if ctx.Err() != nil {
			return ctx.Err()
		}
		logf("WARN ntfy attempt %d/5 failed: %v", attempt, err)
		if sleepCtx(ctx, time.Duration(attempt)*5*time.Second) != nil {
			return ctx.Err()
		}
	}
	return lastErr
}

func (m *monitor) notifyBestEffort(ctx context.Context, title, message string, priority int, tags []string, click string) {
	if err := m.notify(ctx, title, message, priority, tags, click); err != nil {
		logf("ERROR notification %q not delivered: %v", title, err)
	}
}

func (m *monitor) detectionMessage(d *detection) string {
	var b strings.Builder
	b.WriteString(d.PostURL + "\n")
	if d.Note != "" {
		b.WriteString("\n" + d.Note + "\n")
	}
	if len(d.Files) > 0 {
		if m.cfg.autoDownload {
			n := len(d.Files)
			if n > m.cfg.maxFiles {
				n = m.cfg.maxFiles
			}
			fmt.Fprintf(&b, "\nDownloading %d file(s) to %s.\n", n, m.cfg.outputDir)
		}
		fmt.Fprintf(&b, "\nDirect files (%d):\n%s\n", len(d.Files), strings.Join(d.Files, "\n"))
	}
	if len(d.Magnets) > 0 {
		fmt.Fprintf(&b, "\nMagnet links (%d):\n%s\n", len(d.Magnets), strings.Join(d.Magnets, "\n"))
	}
	if len(d.Pages) > 0 {
		fmt.Fprintf(&b, "\nDownload links (%d):\n", len(d.Pages))
		for _, l := range d.Pages {
			fmt.Fprintf(&b, "%s: %s\n", truncRunes(l.Text, 60), l.URL)
		}
	}
	if len(d.Files)+len(d.Magnets)+len(d.Pages) == 0 {
		b.WriteString("\nNo download or magnet links found; open the page to check.\n")
	}
	// ntfy's default message limit is 4096 bytes; cut on a line boundary.
	s := b.String()
	const limit = 3900
	if len(s) > limit {
		cut := strings.LastIndex(s[:limit-100], "\n")
		if cut < 0 {
			cut = limit - 100
		}
		s = s[:cut] + "\n... truncated; the full list is in the monitor log and " + filepath.Base(m.statePath)
	}
	return s
}

// ---------------------------------------------------------------- downloads

var errTooBig = errors.New("file exceeds MAX_DOWNLOAD_SIZE")

type countingReader struct {
	r        io.Reader
	n        *atomic.Int64
	lastRead *atomic.Int64
	base     int64
	limit    int64
}

func (c *countingReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	if n > 0 {
		total := c.n.Add(int64(n))
		c.lastRead.Store(time.Now().UnixNano())
		if c.limit > 0 && c.base+total > c.limit {
			return n, errTooBig
		}
	}
	return n, err
}

// sanitizeName reduces a server- or URL-supplied name to a safe single path element.
func sanitizeName(name string) string {
	name = path.Base(strings.ReplaceAll(name, "\\", "/"))
	var b strings.Builder
	for _, r := range name {
		if unicode.IsLetter(r) || unicode.IsDigit(r) || strings.ContainsRune(" ._-()[]+,=@", r) {
			b.WriteRune(r)
		} else {
			b.WriteRune('_')
		}
	}
	s := strings.TrimSpace(strings.TrimLeft(strings.TrimSpace(b.String()), "."))
	if len(s) > 200 {
		ext := filepath.Ext(s)
		if len(ext) > 20 {
			ext = ""
		}
		s = strings.TrimSpace(truncRunes(s[:len(s)-len(ext)], 197-len(ext))) + ext
	}
	if strings.Trim(s, "_. ") == "" {
		return ""
	}
	return s
}

func urlFileName(raw string) string {
	if u, err := url.Parse(raw); err == nil {
		return sanitizeName(u.Path)
	}
	return ""
}

func chooseName(resp *http.Response, raw string) string {
	if cd := resp.Header.Get("Content-Disposition"); cd != "" {
		if _, params, err := mime.ParseMediaType(cd); err == nil {
			if n := sanitizeName(params["filename"]); n != "" {
				return n
			}
		}
	}
	if n := sanitizeName(resp.Request.URL.Path); n != "" {
		return n
	}
	if n := urlFileName(raw); n != "" {
		return n
	}
	return "download-" + shortHash(raw)
}

func (m *monitor) exists(name string) bool {
	_, err := os.Lstat(filepath.Join(m.cfg.outputDir, name))
	return err == nil
}

func (m *monitor) uniqueName(name string) string {
	ext := filepath.Ext(name)
	stem := strings.TrimSuffix(name, ext)
	cand := name
	for i := 1; m.exists(cand) || m.exists(cand+".part"); i++ {
		cand = fmt.Sprintf("%s (%d)%s", stem, i, ext)
	}
	return cand
}

func (m *monitor) download(ctx context.Context, rawURL string, ds *dlState) (int64, error) {
	const attempts = 8
	var err error
	for attempt := 1; attempt <= attempts; attempt++ {
		if err = m.waitForVPN(ctx); err != nil {
			return 0, err
		}
		var size int64
		var retry bool
		size, retry, err = m.downloadOnce(ctx, rawURL, ds)
		if err == nil {
			return size, nil
		}
		if ctx.Err() != nil {
			return 0, ctx.Err()
		}
		if !retry {
			return 0, err
		}
		wait := time.Duration(attempt) * 15 * time.Second
		if wait > 2*time.Minute {
			wait = 2 * time.Minute
		}
		logf("WARN download attempt %d/%d failed: %v; retrying in %s", attempt, attempts, err, wait)
		if sleepCtx(ctx, wait) != nil {
			return 0, ctx.Err()
		}
	}
	return 0, err
}

// downloadOnce makes one attempt, resuming an existing .part file with a Range request.
// retry reports whether another attempt could plausibly succeed.
func (m *monitor) downloadOnce(parent context.Context, rawURL string, ds *dlState) (size int64, retry bool, err error) {
	ctx, cancel := context.WithCancelCause(parent)
	defer cancel(nil)

	var offset int64
	partPath := ""
	if ds.Name != "" {
		partPath = filepath.Join(m.cfg.outputDir, ds.Name+".part")
		if fi, err := os.Stat(partPath); err == nil {
			offset = fi.Size()
		}
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return 0, false, err
	}
	req.Header.Set("User-Agent", m.cfg.userAgent)
	if offset > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", offset))
	}
	resp, err := m.dlClient.Do(req)
	if err != nil {
		return 0, true, err
	}
	defer resp.Body.Close()

	total := int64(-1)
	appendMode := false
	switch {
	case resp.StatusCode == http.StatusOK:
		total = resp.ContentLength
	case resp.StatusCode == http.StatusPartialContent && offset > 0:
		mm := reCRange.FindStringSubmatch(resp.Header.Get("Content-Range"))
		if mm == nil || mm[1] != strconv.FormatInt(offset, 10) {
			os.Remove(partPath)
			return 0, true, fmt.Errorf("server resumed at the wrong offset (%q); restarting from zero", resp.Header.Get("Content-Range"))
		}
		if mm[2] != "*" {
			total, _ = strconv.ParseInt(mm[2], 10, 64)
		}
		appendMode = true
	case resp.StatusCode == http.StatusRequestedRangeNotSatisfiable && offset > 0:
		mm := reCRange.FindStringSubmatch(resp.Header.Get("Content-Range"))
		if mm != nil && mm[2] == strconv.FormatInt(offset, 10) {
			return m.finalize(partPath, ds, offset) // the .part was already complete
		}
		os.Remove(partPath)
		return 0, true, errors.New("server refused to resume; restarting from zero")
	case resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500:
		return 0, true, fmt.Errorf("HTTP %d", resp.StatusCode)
	default:
		return 0, false, fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	if mt, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type")); mt == "text/html" || mt == "application/xhtml+xml" {
		return 0, false, errors.New("server returned an HTML page, not a file (a landing, login or captcha page; download it by hand)")
	}
	if m.cfg.maxSize > 0 && total > m.cfg.maxSize {
		return 0, false, fmt.Errorf("file is %s, over MAX_DOWNLOAD_SIZE %s", humanBytes(total), humanBytes(m.cfg.maxSize))
	}

	if ds.Name == "" {
		ds.Name = m.uniqueName(chooseName(resp, rawURL))
		partPath = filepath.Join(m.cfg.outputDir, ds.Name+".part")
		m.saveState()
	}
	if !appendMode {
		offset = 0
	}
	flags := os.O_CREATE | os.O_WRONLY | os.O_TRUNC
	if appendMode {
		flags = os.O_CREATE | os.O_WRONLY | os.O_APPEND
	}
	f, err := os.OpenFile(partPath, flags, 0o644)
	if err != nil {
		return 0, false, err
	}

	if offset > 0 {
		logf("resuming %s at %s of %s", ds.Name, humanBytes(offset), sizeOrUnknown(total))
	} else {
		logf("downloading %s (%s) from %s", ds.Name, sizeOrUnknown(total), rawURL)
	}

	var n, lastRead atomic.Int64
	lastRead.Store(time.Now().UnixNano())
	done := make(chan struct{})
	go func() { // stall / VPN watchdog and progress log
		t := time.NewTicker(5 * time.Second)
		defer t.Stop()
		lastLog, lastBytes := time.Now(), int64(0)
		for {
			select {
			case <-done:
				return
			case now := <-t.C:
				if now.Sub(time.Unix(0, lastRead.Load())) > m.cfg.stallTimeout {
					cancel(fmt.Errorf("no data for %s", m.cfg.stallTimeout))
					return
				}
				if err := m.checkVPN(); err != nil {
					cancel(err)
					return
				}
				if now.Sub(lastLog) >= 30*time.Second {
					cur := n.Load()
					rate := float64(cur-lastBytes) / now.Sub(lastLog).Seconds()
					pct := ""
					if total > 0 {
						pct = fmt.Sprintf(" (%.1f%%)", 100*float64(offset+cur)/float64(total))
					}
					logf("  %s: %s / %s%s at %s/s", ds.Name, humanBytes(offset+cur), sizeOrUnknown(total), pct, humanBytes(int64(rate)))
					lastLog, lastBytes = now, cur
				}
			}
		}
	}()

	_, copyErr := io.Copy(f, &countingReader{r: resp.Body, n: &n, lastRead: &lastRead, base: offset, limit: m.cfg.maxSize})
	close(done)
	syncErr := f.Sync()
	closeErr := f.Close()

	switch {
	case errors.Is(copyErr, errTooBig):
		os.Remove(partPath)
		return 0, false, copyErr
	case copyErr != nil:
		if cause := context.Cause(ctx); cause != nil && parent.Err() == nil {
			copyErr = cause
		}
		return 0, true, copyErr
	case syncErr != nil:
		return 0, true, syncErr
	case closeErr != nil:
		return 0, true, closeErr
	}
	got := offset + n.Load()
	if total >= 0 && got != total {
		return 0, true, fmt.Errorf("connection ended at %s of %s", humanBytes(got), humanBytes(total))
	}
	return m.finalize(partPath, ds, got)
}

func sizeOrUnknown(n int64) string {
	if n < 0 {
		return "unknown size"
	}
	return humanBytes(n)
}

func (m *monitor) finalize(partPath string, ds *dlState, size int64) (int64, bool, error) {
	if m.exists(ds.Name) { // something appeared under that name meanwhile; don't overwrite it
		ds.Name = m.uniqueName(ds.Name)
	}
	final := filepath.Join(m.cfg.outputDir, ds.Name)
	if err := os.Rename(partPath, final); err != nil {
		return 0, false, err
	}
	logf("download complete: %s (%s)", final, humanBytes(size))
	return size, false, nil
}

// downloadAll fetches up to MAX_FILES direct files in order, skipping later links that
// carry a file name already downloaded (mirrors of the same file). It returns the
// names it has and the failures that no mirror made up for.
func (m *monitor) downloadAll(ctx context.Context) (got []string, failed []string) {
	d := m.st.Detection
	if d.Downloads == nil {
		d.Downloads = map[string]*dlState{}
	}
	files := d.Files
	if len(files) > m.cfg.maxFiles {
		logf("WARN %d direct files found; downloading only the first %d (MAX_FILES)", len(files), m.cfg.maxFiles)
		files = files[:m.cfg.maxFiles]
	}
	doneNames := map[string]bool{}
	for _, ds := range d.Downloads {
		if ds.Done {
			doneNames[ds.Name] = true
		}
	}
	failedByName := map[string]string{}
	for _, u := range files {
		if ctx.Err() != nil {
			break
		}
		ds := d.Downloads[u]
		if ds == nil {
			ds = &dlState{}
			d.Downloads[u] = ds
		}
		urlName := urlFileName(u)
		if ds.Done {
			got = append(got, ds.Name)
			continue
		}
		if urlName != "" && doneNames[urlName] {
			logf("skipping %s: a file named %s was already downloaded (mirror)", u, urlName)
			continue
		}
		size, err := m.download(ctx, u, ds)
		if err != nil {
			ds.Error = err.Error()
			m.saveState()
			if ctx.Err() != nil {
				break
			}
			logf("ERROR download failed: %s: %v", u, err)
			failedByName[firstNonEmpty(urlName, u)] = fmt.Sprintf("%s: %v", u, err)
			continue
		}
		ds.Done, ds.Size, ds.Error = true, size, ""
		m.saveState()
		got = append(got, ds.Name)
		doneNames[firstNonEmpty(urlName, ds.Name)] = true
		doneNames[ds.Name] = true
	}
	for name, msg := range failedByName {
		if !doneNames[name] {
			failed = append(failed, msg)
		}
	}
	return got, failed
}

func firstNonEmpty(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// ---------------------------------------------------------------- main flow

func (m *monitor) run(ctx context.Context) int {
	for _, dir := range []string{m.cfg.outputDir, m.cfg.stateDir} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			logf("ERROR cannot create %s: %v", dir, err)
			return 1
		}
	}
	if err := m.loadState(); err != nil {
		logf("ERROR %v", err)
		return 1
	}
	if m.st.Completed {
		logf("already completed for this URL and keyword (state %s); delete that file to monitor again", m.statePath)
		return 0
	}

	vpn := "not checked"
	if m.cfg.vpnInterface != "" {
		_, why := vpnUp(m.cfg.vpnInterface)
		vpn = m.cfg.vpnInterface + " (" + why + ")"
	}
	logf("release-monitor %s: url=%s keyword=%q interval=%s ntfy=%s/%s output=%s vpn=%s",
		version, m.cfg.target, m.cfg.keyword, m.cfg.interval, m.cfg.ntfyServer, m.cfg.ntfyTopic, m.cfg.outputDir, vpn)

	if m.st.Detection == nil {
		if m.st.Baselined {
			logf("using the baseline recorded %s (%d matching links ignored)", m.st.BaselineTime.Format(time.RFC3339), len(m.st.BaselinePosts))
		}
		d, err := m.poll(ctx)
		if err != nil {
			if ctx.Err() != nil {
				logf("stopped by signal before anything was detected")
				return 0
			}
			logf("ERROR %v", err)
			return 1
		}
		m.st.Detection = d
		m.saveState()
	} else {
		logf("resuming a detection from %s: %s", m.st.Detection.Time.Format(time.RFC3339), m.st.Detection.PostURL)
	}

	d := m.st.Detection
	if !d.Notified {
		err := m.notify(ctx, "Release detected: "+d.PostTitle, m.detectionMessage(d), m.cfg.ntfyPriority, []string{"rotating_light"}, d.PostURL)
		if err != nil {
			logf("ERROR release notification not delivered: %v", err)
		} else {
			d.Notified = true
			m.saveState()
			logf("notification sent to %s/%s", m.cfg.ntfyServer, m.cfg.ntfyTopic)
		}
	}

	var failed []string
	if m.cfg.autoDownload && len(d.Files) > 0 {
		got, fails := m.downloadAll(ctx)
		failed = fails
		if ctx.Err() != nil {
			logf("stopped by signal during downloads; restart to resume")
			return 0
		}
		if len(failed) == 0 {
			m.notifyBestEffort(ctx, "Download complete: "+d.PostTitle,
				fmt.Sprintf("%d file(s) in %s:\n%s", len(got), m.cfg.outputDir, strings.Join(got, "\n")), 3, []string{"white_check_mark"}, "")
		} else {
			m.notifyBestEffort(ctx, "Download failed: "+d.PostTitle,
				fmt.Sprintf("%d failed, %d OK. Restart the monitor to retry (partial files resume).\n%s",
					len(failed), len(got), strings.Join(failed, "\n")), 4, []string{"warning"}, d.PostURL)
		}
	} else if len(d.Files) > 0 {
		logf("AUTO_DOWNLOAD=false; not downloading %d file(s)", len(d.Files))
	}

	if !d.Notified || len(failed) > 0 {
		logf("finished with problems; exiting 2 so a supervisor restart retries (state: %s)", m.statePath)
		return 2
	}
	m.st.Completed = true
	m.saveState()
	logf("done; exiting (one-shot)")
	return 0
}

// check performs one fetch and prints what the monitor would see, without notifying,
// downloading or writing state. For testing the keyword against the real page.
func check(ctx context.Context, cfg *config) int {
	m := newMonitor(cfg)
	m.st = &state{}
	p, err := m.fetchPage(ctx, cfg.target.String())
	if err != nil {
		logf("ERROR %v", err)
		return 1
	}
	s := m.snapshot(p)
	logf("fetched %s: %s, title %q, %d links, %d magnets", p.url, humanBytes(int64(p.size)), p.title, len(p.links), len(p.magnets))
	logf("keyword %q: in title=%v, text mentions=%d, matching links=%d", cfg.keyword, s.titleMatch, s.count, len(s.posts))
	for _, l := range s.posts {
		logf("  match: %s  %q", l.URL, l.Text)
	}
	files, pages := m.extractDownloads(p, "")
	logf("download links on this page: %d direct files, %d magnets, %d download pages", len(files), len(p.magnets), len(pages))
	for _, f := range files {
		logf("  file: %s", f)
	}
	for _, l := range pages {
		logf("  page: %s  %q", l.URL, l.Text)
	}
	if cfg.ignoreExisting && (len(s.posts) > 0 || s.titleMatch || s.count > 0) {
		logf("NOTE with IGNORE_EXISTING=true these current matches become the baseline and will NOT trigger")
	}
	return 0
}

func main() {
	showVersion := flag.Bool("version", false, "print the version and exit")
	checkOnly := flag.Bool("check", false, "fetch TARGET_URL once and print what matches; no notifications, downloads or state")
	flag.Usage = func() {
		fmt.Fprintf(flag.CommandLine.Output(), "release-monitor %s: configure with environment variables (see config.example)\n\n", version)
		flag.PrintDefaults()
	}
	flag.Parse()
	if *showVersion {
		fmt.Println("release-monitor", version)
		return
	}

	cfg, err := loadConfig()
	if err != nil {
		logf("ERROR %v", err)
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	var code int
	if *checkOnly {
		code = check(ctx, cfg)
	} else {
		code = newMonitor(cfg).run(ctx)
	}
	stop()
	os.Exit(code)
}
