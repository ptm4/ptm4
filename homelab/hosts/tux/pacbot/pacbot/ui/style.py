"""Colours and shapes of the window, in one place."""

# State colours. The same four are used for the status light, the strip under the header and the main button.
GREEN, AMBER, GREY, RED = "#4ec77a", "#f0b04a", "#6f6c68", "#e2504c"

CSS = """
.pacbot, .pacbot scrolledwindow, .pacbot viewport { background-color: #0c0c0e; color: #e9e6e2; }
.pacbot headerbar { background: #0c0c0e; background-image: none; color: #e9e6e2;
  border-bottom: none; box-shadow: none; min-height: 46px; }
.pacbot label { color: inherit; }
.pacbot .dim { color: #9a9792; }
.pacbot .small { font-size: 12px; }

/* The status light: impossible to miss, readable from across the room. */
.pacbot .state { font-weight: 800; font-size: 14px; letter-spacing: 2px; padding: 3px 12px; border-radius: 4px; }
.pacbot .state.running  { background-color: #14331f; color: #4ec77a; }
.pacbot .state.starting { background-color: #3a2c12; color: #f0b04a; }
.pacbot .state.stopped  { background-color: #1e1e22; color: #9a9792; }
.pacbot .state.unavailable { background-color: #3d1617; color: #ff8a84; }
.pacbot .strip { min-height: 3px; }
.pacbot .strip.running  { background-color: #4ec77a; }
.pacbot .strip.starting { background-color: #f0b04a; }
.pacbot .strip.stopped  { background-color: #2a2a30; }
.pacbot .strip.unavailable { background-color: #e2504c; }

.pacbot button.pbtn { background-image: none; background-color: #1b1b20; color: #e9e6e2;
  border: 1px solid #3a3a41; border-radius: 4px; box-shadow: none; text-shadow: none;
  padding: 5px 14px; min-height: 22px; }
.pacbot button.pbtn:hover { border-color: #8a8780; background-color: #232329; }
.pacbot button.pbtn:disabled { opacity: 0.4; }
.pacbot button.pbtn.go { background-color: #1f7a43; border-color: #4ec77a; color: #ffffff; font-weight: 700; }
.pacbot button.pbtn.go:hover { background-color: #27995a; }
.pacbot button.pbtn.stop { background-color: #7d2b2a; border-color: #e2504c; color: #ffffff; font-weight: 700; }
.pacbot button.pbtn.stop:hover { background-color: #a33532; }
.pacbot button.pbtn.tiny { padding: 1px 8px; min-height: 18px; font-size: 12px; }
.pacbot dropdown > button { background-image: none; background-color: #16161a; color: #e9e6e2;
  border: 1px solid #3a3a41; border-radius: 4px; box-shadow: none; min-height: 30px; }
.pacbot switch { background-image: none; background-color: #2a2a30; border: 1px solid #44444c; box-shadow: none; }
.pacbot switch:checked { background-color: #1f7a43; border-color: #4ec77a; }
.pacbot switch slider { background-image: none; background-color: #e9e6e2; box-shadow: none; border: none; }

.pacbot .bar { background-color: #111114; border-bottom: 1px solid #232329; padding: 6px 12px; }
.pacbot .banner { background-color: #3a2c12; color: #f6d9a0; padding: 8px 14px; }
.pacbot .banner.bad { background-color: #3d1617; color: #ffc9c5; }
.pacbot .path { font-family: monospace; font-size: 12px; color: #d9d6d1; }

.pacbot .transcript { padding: 14px 18px; }
.pacbot .who { font-size: 11px; font-weight: 700; letter-spacing: 2px; color: #9a9792; }
.pacbot .who.model { color: #4ec77a; }
.pacbot .msg-user { background-color: #17171b; border: 1px solid #2a2a30; border-radius: 6px; padding: 9px 12px; }
.pacbot .msg-text { font-size: 14px; }
.pacbot .code { background-color: #070708; border: 1px solid #2a2a30; border-radius: 4px; }
.pacbot .code-head { background-color: #131317; border-bottom: 1px solid #2a2a30; padding: 2px 4px 2px 10px; }
.pacbot .code-body { font-family: monospace; font-size: 13px; color: #dedbd6; padding: 9px 12px; }
.pacbot .tool { background-color: #101013; border: 1px solid #25252b; border-radius: 4px; padding: 3px 8px; }
.pacbot .tool-title { font-family: monospace; font-size: 12px; color: #c9c6c1; }
.pacbot .tool-ok { color: #7fc98a; font-weight: 700; font-size: 12px; }
.pacbot .tool-bad { color: #f0b04a; font-weight: 700; font-size: 12px; }
.pacbot .tool-out { font-family: monospace; font-size: 12px; color: #b9b6b1; padding: 6px 4px; }
.pacbot .thinking { font-size: 13px; color: #8f8c87; padding: 4px 4px; }
.pacbot .approve { background-color: #1a160c; border: 1px solid #f0b04a; border-radius: 6px; padding: 10px 12px; }
.pacbot .approve-title { font-weight: 700; color: #f6d9a0; }
.pacbot .note { color: #9a9792; font-size: 12px; }
.pacbot .error { color: #ff8a84; }
.pacbot .logo { border-radius: 8px; }
.pacbot .empty-title { font-size: 20px; font-weight: 800; color: #e9e6e2; }

.pacbot .inputbox { background-color: #111114; border-top: 1px solid #232329; padding: 10px 14px; }
.pacbot textview.input, .pacbot textview.input text { background-color: #16161a; color: #e9e6e2; font-size: 14px; }
.pacbot .inputframe { border: 1px solid #3a3a41; border-radius: 6px; background-color: #16161a; padding: 6px 8px; }
.pacbot .inputframe:focus-within { border-color: #4ec77a; }
.pacbot separator { background-color: #232329; min-height: 1px; }

/* Sidebar with the saved chats */
.pacbot .sidebar { background-color: #101013; border-right: 1px solid #232329; padding: 10px 8px; }
.pacbot .sidebar scrolledwindow, .pacbot .sidebar viewport, .pacbot .sidebar list {
  background-color: #101013; }
.pacbot .sidebar-title { font-size: 11px; font-weight: 700; letter-spacing: 2px; color: #9a9792;
  padding: 6px 6px 2px 6px; }
.pacbot list.history row { padding: 6px 6px; border-radius: 5px; color: #e9e6e2; background-image: none; }
.pacbot list.history row:hover { background-color: #1a1a1f; }
.pacbot list.history row:selected { background-color: #14331f; color: #ffffff; }
.pacbot .history-title { font-size: 13px; }
.pacbot .hist-working { color: #f0b04a; font-weight: 700; }
.pacbot .hist-needs { color: #ff8a84; font-weight: 700; }
.pacbot .hist-new { color: #4ec77a; font-weight: 700; }
.pacbot button.pbtn.ghost { background-color: transparent; border-color: transparent; color: #9a9792; }
.pacbot button.pbtn.ghost:hover { border-color: #3a3a41; color: #e9e6e2; background-color: #1b1b20; }

/* Option chips under the input */
.pacbot button.chip { background-image: none; background-color: #16161a; color: #9a9792;
  border: 1px solid #2f2f36; border-radius: 13px; box-shadow: none; text-shadow: none;
  padding: 2px 11px; min-height: 22px; font-size: 12px; }
.pacbot button.chip:hover { border-color: #6f6c68; color: #e9e6e2; }
.pacbot button.chip:checked { background-color: #14331f; border-color: #4ec77a; color: #b9f0cb; }
.pacbot button.chip.folder { color: #e9e6e2; border-color: #44444c; }
.pacbot button.chip.warn:checked { background-color: #3a2c12; border-color: #f0b04a; color: #f6d9a0; }
.pacbot dropdown.chipdrop > button { min-height: 24px; border-radius: 13px; font-size: 12px; padding: 0 6px; }

.pacbot .changes { background-color: #131a15; border-bottom: 1px solid #1f3a29; padding: 5px 14px; }
.pacbot .table { font-family: monospace; font-size: 13px; color: #dedbd6; background-color: #0a0a0c;
  border: 1px solid #2a2a30; border-radius: 4px; padding: 9px 12px; }
.pacbot .divider { color: #9a9792; font-size: 12px; border-top: 1px solid #2a2a30; padding-top: 8px; }
.pacbot .plan-tag { font-size: 10px; font-weight: 700; letter-spacing: 1px; color: #f0b04a; }
.pacbot.dialog { background-color: #0c0c0e; color: #e9e6e2; }
.pacbot.dialog headerbar { background-color: #111114; }
"""
