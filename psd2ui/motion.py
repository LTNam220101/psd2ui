"""Animation presets for the layout stage.

The PSD is static, so motion is added from a fixed preset vocabulary. Every preset is verification-safe:
looping presets are at the designed pose at 0%, entrance presets end at the designed pose, hover/press
only apply on interaction. `psd2ui verify` captures with infinite animations at t=0 and finite ones
finished, so the pixel diff against the PSD still holds with motion on.

Presets use only %, deg, unitless values (no px), so they need no px2res conversion and survive the
React stage unchanged (keyframes stay local to the SCSS module).
"""

from __future__ import annotations

# name -> (kind, keyframes css or "", how to apply)
PRESETS: dict[str, tuple[str, str, str]] = {
    # ---- idle: loops forever, starts at the designed pose
    "float": ("idle", "@keyframes float { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-6%); } }",
              "animation: float 3s ease-in-out infinite;"),
    "bob": ("idle", "@keyframes bob { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-3%); } }",
            "animation: bob 2.2s ease-in-out infinite;"),
    "sway": ("idle", "@keyframes sway { 0%, 100% { transform: rotate(0deg); } 25% { transform: rotate(3deg); } "
                     "75% { transform: rotate(-3deg); } }",
             "animation: sway 4s ease-in-out infinite; transform-origin: 50% 0; /* top = hanging point */"),
    "pulse": ("idle", "@keyframes pulse { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.06); } }",
              "animation: pulse 1.6s ease-in-out infinite;"),
    "heartbeat": ("idle", "@keyframes heartbeat { 0%, 40%, 80%, 100% { transform: scale(1); } "
                          "20%, 60% { transform: scale(1.08); } }",
                  "animation: heartbeat 2s ease-in-out infinite;"),
    "twinkle": ("idle", "@keyframes twinkle { 0%, 100% { opacity: 1; transform: scale(1); } "
                        "50% { opacity: 0.4; transform: scale(0.85); } }",
                "animation: twinkle 2.4s ease-in-out infinite;"),
    "spin": ("idle", "@keyframes spin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }",
             "animation: spin 20s linear infinite;"),
    "glow": ("idle", "@keyframes glow { 0%, 100% { filter: brightness(1); } 50% { filter: brightness(1.3); } }",
             "animation: glow 2s ease-in-out infinite;"),
    "shine": ("idle", "@keyframes shine { 0% { background-position: 0% 0; } 60%, 100% { background-position: 100% 0; } }",
              "position: relative (keep absolute if already); &::after { content: ''; position: absolute; inset: 0; "
              "pointer-events: none; background: linear-gradient(110deg, transparent 40%, rgba(255,255,255,0.55) 50%, "
              "transparent 60%) no-repeat; background-size: 250% 100%; -webkit-mask: url('<same src>') center / 100% 100% "
              "no-repeat; mask: url('<same src>') center / 100% 100% no-repeat; animation: shine 3s ease-in-out infinite; }"
              " (write the ::after as a separate `.x::after` rule)"),
    # ---- enter: plays once on mount, ends at the designed pose
    "fade-in": ("enter", "@keyframes fade-in { from { opacity: 0; } }",
                "animation: fade-in 0.5s ease-out both;"),
    "fade-up": ("enter", "@keyframes fade-up { from { opacity: 0; transform: translateY(8%); } }",
                "animation: fade-up 0.6s cubic-bezier(0.2, 0.8, 0.2, 1) both;"),
    "zoom-in": ("enter", "@keyframes zoom-in { from { opacity: 0; transform: scale(0.85); } }",
                "animation: zoom-in 0.45s cubic-bezier(0.2, 0.8, 0.2, 1) both;"),
    "slide-left": ("enter", "@keyframes slide-left { from { opacity: 0; transform: translateX(-8%); } }",
                   "animation: slide-left 0.6s cubic-bezier(0.2, 0.8, 0.2, 1) both;"),
    "slide-right": ("enter", "@keyframes slide-right { from { opacity: 0; transform: translateX(8%); } }",
                    "animation: slide-right 0.6s cubic-bezier(0.2, 0.8, 0.2, 1) both;"),
    "pop": ("enter", "@keyframes pop { 0% { opacity: 0; transform: scale(0.6); } 70% { opacity: 1; transform: scale(1.06); } "
                     "100% { transform: scale(1); } }",
            "animation: pop 0.5s ease-out both;"),
    # ---- hover / press: interaction only
    "hover-lift": ("hover", "", "transition: transform 0.2s ease; &:hover { transform: translateY(-4%); }"),
    "hover-scale": ("hover", "", "transition: transform 0.2s ease; &:hover { transform: scale(1.05); }"),
    "hover-bright": ("hover", "", "transition: filter 0.2s ease; &:hover { filter: brightness(1.15); }"),
    "press": ("hover", "", "transition: transform 0.1s ease; &:active { transform: scale(0.96); }"),
}

DEFAULTS = """Default motion when the element list has no `motion` (keep it subtle, the design stays the hero):
- primary call-to-action button (the biggest/most prominent button): pulse or heartbeat + press; add shine when it
  is a bright image button
- other buttons, tabs, links, icons that act as buttons: hover-bright + press
- decorative floating objects (stars, balloons, planets, coins, sparkles): float / bob / twinkle, each with a
  different duration (±30%) and animation-delay so they do not move in sync
- hanging things (lanterns, tags): sway; light rays / halos behind art: spin (slow)
- hero artwork / main panel: zoom-in or fade-up on enter; title and description: fade-up with 0.1s steps
- repeated list items (data-list): fade-up or pop with a 0.06s stagger (nth-child animation-delay)
- popup roots: zoom-in, their dim overlay: fade-in
- never put looping motion on texts that carry data (data-field) or on body copy"""


def prompt_section() -> str:
    rows = []
    for name, (kind, kf, use) in PRESETS.items():
        rows.append(f"- {name} ({kind}): {use}" + (f"\n    {kf}" if kf else ""))
    return ("Motion (animation) rules:\n"
            "- Use ONLY these presets; copy the @keyframes of each preset you use into the CSS once, unchanged, and apply\n"
            "  it as shown (you may change duration/delay/transform-origin, never the keyframes).\n"
            "- Every animated element carries data-anim=\"<preset> [<preset>…]\" listing its presets.\n"
            "- A transform animation and a hover/press transform on the same element fight: put one of them on a wrapper\n"
            "  or inner element. Do not use transform for layout on animated elements.\n"
            "- Elements with `motion` in the JSON must get exactly that motion (trigger: idle/enter/hover, delay in s).\n"
            + "\n".join(rows) + "\n" + DEFAULTS + "\n")


def kind(preset: str) -> str | None:
    p = PRESETS.get(preset)
    return p[0] if p else None
