# Crux v2 — Landing Page Creative, Motion & Architecture Direction Spec

> **Status:** Locked Specification · **Round 2 UX & Visual Elevation Active (§7)** · Branch `ui`
> **Owner:** `@architect` (Creative & Motion Art Director)
> **Consumers:** `@backend` (§4 locked, unchanged), `@frontend-core` (§2, §5, §7), `@frontend-labs` (§2, §5, §7), `@verifier` (§6, §7.5)
> **Precedence:** **§7 supersedes §3's Round 1 developer-dense copy and flat card framing.** §2 (Locked Motion Language), §4 (`GET /api/public/showcase` & routes), and §5 (TypeScript types & component exports) remain **100% locked and unchanged**.
> **Verification Rule:** Every claim, metric, receipt ID, protocol, and formula referenced on `/` corresponds to a real verifiable module in `src/crux/` and `crux-vault/registry.yaml`.

---

## 1. Creative Brief & Brand Identity

### 1.1 One-Line Creative Brief (`motion-art-direction` Contract)

```text
PIECE:        Crux v2 Interactive Landing Page (served at `/`, launching Cockpit at `/app`)
AUDIENCE:     DeFi risk engineers, quant researchers, and crypto-native analysts skeptical of AI hype
ONE MESSAGE:  Every claim is cryptographically receipted, adversarially cross-examined, and unconditionally scored—zero hallucination by construction.
PLATFORM:     FastAPI-served React/Vite web showcase (1440px desktop primary, 390px mobile parity, dark-only)
DURATION:     Scroll-driven 8-section editorial narrative + tactile micro-labs (base motion unit 0.4s)
MOOD:         Forensic, Surgical, Unhurried
BRAND CUES:   Obsidian Editorial + Forensic Intelligence Terminal (continuity with `/app` cockpit: `#07090e` canvas, 1px white-alpha hairlines, top-edge catchlight, IBM Plex Sans + Instrument Serif display + JetBrains Mono tabular-nums, surgical emerald/cyan/amber/rose status semantics)
CONSTRAINTS:  ZERO purple/violet AI gradients, ZERO generic SaaS blobs, ZERO bouncy springs on financial/forensic elements, ZERO personalized trade-sizing directives (`Impersonal research telemetry only`), ZERO secret/private leakage on `/api/public/showcase`
REFERENCE:    Linear (hairline obsidian spatial discipline) · Stripe Press / editorial indexes (typographic gravitas) · Bloomberg / on-chain forensic terminals (verifiable cryptographic telemetry)
```

The three load-bearing mood adjectives govern every creative decision:
- **Forensic** — Show cryptographic provenance (`[E-xxxxxxxxxxxx]`, SHA-256 digests, pinned block heights/slots, exact Decimal figures). Never hand-wave with abstract marketing buzzwords.
- **Surgical** — 1px hairlines, tight contrast hierarchy, razor-clean deceleration curves, strict status colors that mean one thing only.
- **Unhurried** — Generous obsidian negative space, measured `0.4s`–`0.8s` settles, explicit stillness holds (`>= 0.3s`), and calm legibility.

### 1.2 Visual Design System (Obsidian Editorial)

Designed for seamless continuity with the existing Intelligence Cockpit (`src/crux/dashboard/static/index.html`) while elevating `/` to an Awwwards-grade editorial showcase.

#### Color Palette (Strict Semantic Discipline)

| Token | Value | Role |
|---|---|---|
| `--bg-obsidian` | `#07090e` | Primary page canvas (deep obsidian) |
| `--bg-elevated` | `#0c1018` | Primary cards, interactive lab shells, panels |
| `--bg-surface-2` | `#111622` | Elevated hover surfaces, code/JSON wells, spotlights |
| `--bg-glass` | `rgba(11, 14, 20, 0.80)` | Sticky navbar & inline popovers (`backdrop-filter: blur(14px)`) |
| `--border-hairline` | `rgba(255, 255, 255, 0.08)` | Default structural 1px rules and panel outlines |
| `--border-strong` | `rgba(255, 255, 255, 0.14)` | Interactive hover borders & selected framing |
| `--border-active` | `rgba(255, 255, 255, 0.24)` | Active focus/selected container edge |
| `--catchlight` | `inset 0 1px 0 0 rgba(255, 255, 255, 0.07)` | Subtle top-edge architectural light bevel |
| `--ink-primary` | `#eef1f6` | Headlines, key figures, primary UI labels |
| `--ink-secondary` | `#b6c0d2` | Body copy, analytical prose, descriptions |
| `--ink-muted` | `#8490a6` | Eyebrows, timestamps, metadata (~5.6:1 contrast on `#07090e`) |

#### Surgical Status Semantics (Meaning-Only — NEVER Decorative)

| Semantic | Base Hex | Text Ink | Subtle Surface | Subtle Border | Used Exclusively For |
|---|---|---|---|---|---|
| **Emerald (`ok`)** | `#10b981` | `#34d399` | `rgba(16, 185, 129, 0.10)` | `rgba(16, 185, 129, 0.28)` | `VERIFIED` receipts, Gate D2 `PASS`, `RESILIENT`, Promotion Approved, Live Vault telemetry |
| **Cyan (`info`)** | `#38bdf8` | `#38bdf8` | `rgba(56, 189, 248, 0.10)` | `rgba(56, 189, 248, 0.28)` | Blue Bench (Upside), Chain/Oracle links, Stage 2 Quant, Active Focus Ring |
| **Amber (`warn`)** | `#f59e0b` | `#fbbf24` | `rgba(245, 158, 11, 0.10)` | `rgba(245, 158, 11, 0.30)` | `[UNVERIFIED]` fail-closed gap, `PRESSURED`, Q1 Quarantine, Pending Gate, Unresolved Crux |
| **Rose (`crit`)** | `#f43f5e` | `#fb7185` | `rgba(244, 63, 94, 0.11)` | `rgba(244, 63, 94, 0.30)` | Gate D2 `BLOCKED`, Red Bench (Forensic Skeptic), `REFLEXIVE_RISK`, `403` Blocked Egress/SSRF |

> **Hard Anti-Slop Ban:** ZERO purple, violet, magenta, or rainbow gradients (`#7c3aed`, `#a855f7`, `from-purple-*`, `to-pink-*` are strictly forbidden). Background atmosphere uses only a faint monochrome/cool-slate radial zenith wash (`rgba(255, 255, 255, 0.03)`) and a `<= 6%` opacity architectural coordinate grid.

#### Typography Hierarchy

Load via Google Fonts in `landing/index.html` (`display=swap`):
- **Editorial Display (`--font-display`):** `'Instrument Serif', Georgia, serif` — used strictly for restrained editorial italic emphasis inside hero/section headlines (high-contrast editorial polish without hurting technical clarity).
- **Geometric Sans (`--font-sans`):** `'IBM Plex Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif` — 100% brand continuity with the `/app` cockpit.
- **Forensic Monospace (`--font-mono`):** `'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace` — mandatory `font-variant-numeric: tabular-nums` on **every** number, USD value, percentage, bps, Z-score, probability, hash, block height, and `[E-...]` chip.

| Role | Font & Weight | Size / Line-Height | Tracking |
|---|---|---|---|
| Hero H1 | `--font-sans` 600 (+ `--font-display` italic accent) | `clamp(2.5rem, 4.8vw, 4.25rem)` / `1.05` | `-0.03em` |
| Section H2 | `--font-sans` 600 (+ optional `--font-display` italic word) | `clamp(1.75rem, 3vw, 2.5rem)` / `1.12` | `-0.025em` |
| Eyebrow / Tag | `--font-mono` 500 uppercase | `11px` / `1.3` | `+0.12em` |
| Lead Prose | `--font-sans` 400 | `16px–17px` / `1.6` (max `62ch`) | `-0.005em` |
| Body / Card | `--font-sans` 400–500 | `14px` / `1.55` | `0` |
| Forensic Data | `--font-mono` 500 `tabular-nums` | `12px–13px` / `1.45` | `0` |

#### Layout & Responsive Guardrails
- Max container width: `1280px` (`max-w-7xl mx-auto px-5 sm:px-6 lg:px-8`).
- Section vertical rhythm: `py-20 lg:py-28` with `1px` `--border-hairline` section dividers.
- Mobile (`390x844`): Single-column clean stacking, horizontally scrollable chip strips wrapped cleanly or contained inside overflow-safe containers, **strictly zero horizontal page overflow (`document.documentElement.scrollWidth <= window.innerWidth`)**.

---

## 2. Locked Motion Language Spec (`motion-art-direction`)

### 2.1 Tone & Energy Matrix Placement
- **Cell:** **Calm + Sharp** (Premium Forensic Tech / Institutional Fintech).
- **Rule:** Every animated component in `landing/src/components/*` MUST import easing curves, durations, stagger intervals, and travel budgets exclusively from `landing/src/motion/tokens.ts` and `landing/src/motion/primitives.tsx`. No inline ad-hoc bezier curves or toy springs.

### 2.2 Locked Motion-Language Spec Table

| Property | Locked Specification | Code Constant (`landing/src/motion/tokens.ts`) |
|---|---|---|
| **Primary Easing (Entrances, Landings, Morphs — ~90%)** | `cubic-bezier(0.22, 1, 0.36, 1)` (emphasized deceleration, surgical settle) | `EASE_ENTER = [0.22, 1, 0.36, 1] as const` |
| **Exit Easing (Dismissals / Exits ONLY)** | `cubic-bezier(0.4, 0, 1, 1)` (clean accelerate away) | `EASE_EXIT = [0.4, 0, 1, 1] as const` |
| **Third Curve (Ambient Texture Loops ONLY)** | `linear` ONLY on `>= 12s` continuous hairline drift / SVG flow dashes | `EASE_AMBIENT = "linear" as const` |
| **Forbidden Curves** | Default CSS `ease`, `ease-out-back`, Framer `type: "spring"` with bounce/overshoot | **AUDIT DEFECT IF PRESENT** |
| **Base Timing Unit** | `0.4s` (`400ms`) — ALL UI durations are strict multiples of `BASE_UNIT` | `BASE_UNIT = 0.4` |
| **Duration Scale** | Micro `0.2s` (`0.5×`) · Enter `0.4s` (`1.0×`) · Macro `0.8s` (`2.0×`) · Ambient `12.0s` (`30×`) | `DURATION = { micro: 0.2, enter: 0.4, macro: 0.8, ambient: 12.0 }` |
| **Transition Family** | Shared-element match-cut (`layoutId`) + calibrated crossfade (`opacity` + micro-translate) | No wipes, spins, flips, or dramatic zooms |
| **Stagger Rhythm** | `60ms` (`0.06s`) cascade, top-to-bottom / left-to-right (max 6 staggered siblings) | `STAGGER = 0.06` |
| **Motion Intensity Budget** | Travel `<= 24px` (`sm: 8`, `md: 16`, `lg: 24`), Scale `0.96 -> 1.0`, **Overshoot `0%`** | `TRAVEL = { sm: 8, md: 16, lg: 24 }`, `SCALE_ENTER = 0.96` |
| **Hold Discipline** | `>= 0.3s` stillness between sequential beats; `>= 0.5s` settled hold after numeric count-ups | `HOLD = { beat: 0.3, metric: 0.5 }` |

### 2.3 Three-Tier Motion Hierarchy (One Hero Per Frame)

| Tier | Role | Motion Rules |
|---|---|---|
| **Tier 1 — Hero (Primary)** | The single focal interactive artifact of the active viewport (e.g., Hero Receipt Inspector, Active Pipeline/Gate D2 Diff, Blind Court Adjudication Stage, Contagion Graph Propagation, 4-Regime Stress Readout) | `0.4s`–`0.8s` `EASE_ENTER`, `scale 0.96->1.0` or `y: 16->0`, shared `layoutId` continuity |
| **Tier 2 — Support (Secondary)** | Section eyebrows, filter tabs, stage steppers, evidence chips, secondary metadata rows | `0.2s`–`0.4s` `EASE_ENTER`, `y <= 12px`, `60ms` stagger; yields visually to Hero |
| **Tier 3 — Texture (Ambient)** | Top scroll hairline progress bar, faint obsidian coordinate grid (`<= 6%` opacity), slow `12s` subtle flow along active contagion edges, live vault telemetry pulse | Subliminal only; zero high-contrast flashes; completely frozen under `prefers-reduced-motion` |

### 2.4 Single Signature "Wow" Moment
- **Section 4 — Blind Court Parallel Isolation & Cross-Model FinCom Adjudication** (`BlindCourtLab.tsx`): Clicking **"Convene Blind Court"** triggers a choreographed, hold-disciplined 3-stage sequence (`Stage 1: Parallel Blue/Red Benches separated by an illuminated Zero Cross-Talk Isolation Wall` -> `0.4s hold` -> `Stage 2: Gate D1 Sanitizer + Stage 2 Deterministic Quant CalcReceipt` -> `0.4s hold` -> `Stage 3: Cross-Model Judge FinCom Verdict + Typed CruxForecastContract` with clickable inline `[E-...]` evidence popovers).
- All other sections maintain disciplined forensic utility so this moment lands with authority rather than visual competition.

### 2.5 Pacing Map Across Scroll Sections

```text
Energy
 5 |                       [4. Blind Court Lab — Signature Peak]
 4 |       [2. Hero+Receipt]                 [5. Contagion+Stress]
 3 |                 [3. Pipeline+D2]                     [6. Watchdog+Ratchet]     [8. Vault Explorer]
 2 |                                                                       [7. Security Fortress]  [8b. Closing CTA Hold]
 1 | [1. Sticky Navbar Anchor]
   +---------------------------------------------------------------------------------------------------------------------> Scroll
```

### 2.6 Restraint Pass — What MUST Stay Static (Audit Checklist)
1. **Readable Prose & Verdict Text:** Once revealed, body copy, Blue/Red bench prose, and Judge conclusions NEVER loop-animate, shimmer, or pulse.
2. **Cryptographic Strings & Addresses:** SHA-256 digests, EIP-55 addresses, Solana Base58 mints, and `CruxForecastContract` JSON keys MUST NOT run fake "Matrix hacker scrambling" loops after load—they must stay crisp, selectable, and copyable.
3. **Chart Axes, Table Headers & Schema Keys:** Always pinned and static while data bars smoothly interpolate.
4. **Financial Quantities (`AnimatedMetric`):** Ease monotonically from old value to new value over `0.4s`–`0.8s` using `EASE_ENTER`, **0% overshoot**, and hold cleanly (`>= 0.5s`).
5. **Navbar Geometry:** Fixed height (`60px`), never collapses or jumps; only border alpha / backdrop opacity subtly transitions (`0.2s`) once scrolled past `24px`.
6. **Zero Ambient Distractions:** No floating icons, no rotating 3D coins, no scrolling faux price tickers, no competing simultaneous viewport reveals.

### 2.7 Accessibility & `prefers-reduced-motion` Rules
- Root `<App />` MUST be wrapped in `<MotionConfig reducedMotion="user">`.
- `landing/src/motion/primitives.tsx` MUST check `useReducedMotion()`:
  - Collapse `y` / `x` travel to `0` and `scale` to `1` (opacity crossfade `<= 0.2s` only).
  - Snap `AnimatedMetric` values immediately without frame-by-frame interpolation.
  - Disable continuous ambient SVG path dashes / telemetry dot pulses.
  - Auto-stepping in `BlindCourtLab` still advances cleanly across stages (with instant crossfade) and exposes direct manual stage tabs so keyboard/reduced-motion users have full control.
- Every interactive tab/pill/chip/node MUST be keyboard-focusable (`<button>`, `aria-pressed` or `role="tab"`/`aria-selected`, crisp `2px solid #38bdf8` `:focus-visible` ring).

---

## 3. Section-by-Section Narrative, Shot Direction & Interactive Blueprint

### Section 1 — Sticky Minimal Glass Navbar
- **Component:** `landing/src/components/Navbar.tsx` (`@frontend-core`)
- **Shot Direction:**
  - *Purpose:* Grounded architectural anchor linking the showcase seamlessly into the live `/app` cockpit.
  - *Hero:* Brand wordmark (`CRUX` geometric obsidian monogram + `v2` mono pill) on the left; primary `Launch Cockpit` CTA (`/app`) on the right.
  - *Support:* 6 concise jump links (`Pipeline`, `#pipeline`; `Blind Court`, `#court`; `Risk Lab`, `#risk`; `Watchdog`, `#watchdog`; `Security`, `#security`; `Vault`, `#vault`) + Live Vault Telemetry Pill (`{protocol_count} Protocols · {verified_receipt_count} Verified Receipts`, hydrated from `data.telemetry`).
  - *Texture:* `2px` hairline scroll-progress indicator along the navbar's bottom border driven by `useScroll()` + `scaleX` (hidden under reduced motion).
  - *Restraint:* Fixed `60px` height; on mobile (`< 768px`), jump links collapse into a crisp toggle menu drawer (`0.2s` reveal) while Brand + `Launch Cockpit` remain visible on a single clean row.

### Section 2 — Cinematic Hero + Interactive Live Evidence Receipt Inspector
- **Component:** `landing/src/components/HeroSection.tsx` (`@frontend-core`)
- **Anchor:** `#hero`
- **Shot Direction:**
  - *Purpose:* Immediately prove Crux v2's zero-hallucination premise before the first scroll—not with a static mockup, but with a real verifiable SHA-256 `EvidenceReceipt`.
  - *Hero (Right 5 cols desktop / below CTA mobile):* **Live Evidence Receipt Inspector** scales `0.96 -> 1.0` over `0.8s` (`EASE_ENTER`).
  - *Support (Left 7 cols desktop):* Eyebrow (`LOCAL-FIRST CRYPTO FORENSICS · GATE D2 ENFORCED`), Editorial H1 (*"Crypto research that is* *cryptographically receipted*—*never hallucinated."* with `cryptographically receipted` in `--font-display` italic), concise 2-sentence thesis grounded in real Crux architecture, dual CTAs (`Launch Intelligence Cockpit →` -> `/app`, `Explore Pipeline` -> `#pipeline`), and a 4-cell mono telemetry rail (`50 Canonical Protocols`, `6 Chains`, `381 Verified Receipts`, `±0.5% Gate D2 Tolerance`).
  - *Texture:* Subtle radial top zenith wash (`rgba(255,255,255,0.03)`) + faint `48px` architectural grid masked softly at edges.
- **Interactive Spec:**
  - Protocol chip strip (`layoutId="hero-receipt-pill"`): `Aave` (`[E-d517ac993ce8]`), `Hyperliquid` (`[E-f847478c796f]`), `Pendle` (`[E-a5c6b2c2adf6]`), `PYUSD Solana` (`[E-464e403ce109]`).
  - Displays the real `EvidenceReceipt` fields hydrated from `data.featured_receipts` (with deterministic fallback):
    - `receipt_id`, `status` (`VERIFIED` emerald pill), `verifier_name`, `source_id`, `chain_id` + `chain_label`, pinned `block_or_bar_ts` (explicit callout: `Never "latest"`), `raw_payload_sha256` (truncated mono with copy button), and exact `extracted_metrics` key-value table in `tabular-nums`.
  - **"Verify SHA-256 Proof"** button: Runs a crisp `0.4s` deterministic check state confirming `SHA-256 Digest Verified · Pinned Timestamp · Decimal-Exact` (toggles cleanly per selected receipt, zero fake scrambling).

### Section 3 — Interactive 5-Stage Zero-Hallucination Pipeline Explorer + Gate D2 Linter
- **Component:** `landing/src/components/PipelineExplorer.tsx` (`@frontend-core`)
- **Anchor:** `#pipeline`
- **Shot Direction:**
  - *Purpose:* Show the physical engineering path from raw on-chain RPCs to an immutable ledger, culminating in the non-LLM Gate D2 linter that makes hallucination structurally impossible.
  - *Hero:* Active Stage Detail + Interactive **Gate D2 Citation Linter Sandbox**.
  - *Support:* 5-stage numbered pipeline rail (`01`–`05`) with `layoutId="pipeline-active-stage"` indicator and `60ms` staggered entry.
  - *Texture:* Thin `1px` connector track connecting stages `01 -> 05`.
- **Interactive Spec:**
  - **5 Clickable Pipeline Stages:**
    1. `01 Canonical Registry` — `crux-vault/registry.yaml` (Gate V1.2: 50 protocols across 6 chains; EIP-55 checksum / Solana Base58 mint uniqueness; zero ticker collision).
    2. `02 Air-Gapped Sandbox` — `--network=internal`, read-only `/vault:ro`, 0 secrets in container; all reads traverse Read-Only Data Proxy (`src/crux/proxy/app.py`).
    3. `03 Deterministic Verifiers` — 5 exact-Decimal Python verifiers (`evm_proxy_admin_audit`, `solana_mint_authority_audit`, `protocol_economics_audit`, `exit_liquidity_audit`, `github_governance_audit`) emitting immutable `E-<12hex>.json` receipts before any LLM sees data.
    4. `04 Universal Gate D2 Linter` — `src/crux/gates/citation_linter.py` (non-LLM fail-closed regex + Decimal check enforcing `±0.5%` metric parity, freshness TTL, and verbatim `[UNVERIFIED]` tagging on both FastPath & DeepPath).
    5. `05 SHA-256 Hash-Chained Ledger` — `src/crux/ledger/store.py` (append-only `prev_hash -> entry_hash` from `GENESIS_HASH`, atomic mirror sync, 6 pinned typed JSON oracle templates, unconditional `{0, 1}` Brier scoring).
  - **Interactive Gate D2 Linter Sandbox (Always accessible directly beside/below the stage detail):**
    - Segmented mode toggle (`layoutId="gate-d2-toggle"`): **`Verified Draft (PASS)`** vs **`Uncited / Drifted Draft (REJECTED)`**.
    - **PASS State (Emerald):** Shows authentic Aave forensic lines:
      - *"Aave generated $84,109,066.00 in 30-day protocol fees with a 22.5% revenue capture ratio [E-d517ac993ce8]."*
      - *"$250,000 CEX sell probe incurs 117.0 bps impact across $366,628.06 ±2% book depth [E-031b87c7ae68]."*
      - Output console: `lint_markdown_output() -> passed=True · checked_metrics=4 · checked_citations=2 · violations=0 · COMMIT ALLOWED`.
    - **REJECTED State (Rose):** Shows mutated LLM draft violating 3 real linter rules:
      - `Line 1 [METRIC_DRIFT]`: *"Aave generated $95.0M in 30-day fees [E-d517ac993ce8]"* — deviates `12.9% > 0.5%` tolerance.
      - `Line 2 [UNCITED_METRIC]`: *"Exit slippage on a $250k market sell is only 45 bps."* — numeric metric without fresh `VERIFIED [E-...]` citation.
      - `Line 3 [MISSING_UNVERIFIED_TAG]`: *"PYUSD fee accrual confirmed via [E-be53504a6f80]."* — cites `UNVERIFIED` receipt without verbatim `[UNVERIFIED]`.
      - Output console: `lint_markdown_output() -> passed=False · violations=3 · FAIL-CLOSED: WRITE BLOCKED`.

### Section 4 — Interactive Blind Court Lab *(Signature "Wow" Moment)*
- **Component:** `landing/src/components/BlindCourtLab.tsx` (`@frontend-labs`)
- **Anchor:** `#court`
- **Shot Direction:**
  - *Purpose:* Demonstrate how Crux defeats confirmation bias and polite LLM sycophancy via isolated blind adversarial benches + cross-model adjudication (`src/crux/agents/crux_court.py`, Gate V4.1).
  - *Hero:* The 3-stage Courtroom Stage (Parallel Blue/Red Benches -> Gate D1 & Stage 2 Quant -> Cross-Model Judge FinCom Verdict & `CruxForecastContract`).
  - *Support:* Protocol selector tabs (`Aave`, `Hyperliquid`, `Pendle`, `PYUSD Solana`), **"Convene Blind Court"** primary trigger, and manual stage progress pills (`Stage 1`, `Stage 2`, `Stage 3`).
  - *Texture:* Subtle illuminated vertical Isolation Wall hairline separating Blue (Cyan) and Red (Rose) benches during Stage 1.
  - *Hold Discipline:* When "Convene Blind Court" is triggered, Stage 1 lands (`0.4s`) and holds (`>= 0.5s`), then Stage 2 illuminates (`0.4s`) and holds (`>= 0.4s`), then Stage 3 Judge Verdict & Forecast Contract land (`0.4s`). Clicking any stage tab jumps cleanly with `0.4s` crossfade.
- **Interactive Spec:**
  - **4 Real Protocol Cases** (grounded in actual saved vault receipts from `crux-vault/protocols/`):
    1. **Aave (`eip155:1`)** — Blue cites `$84,109,066.00` 30d fees / `22.5%` revenue ratio `[E-d517ac993ce8]` & Sourcify/Etherscan verified EIP-1967 proxy `[E-eb4b9007dab2]`; Red cites `97.6%` top-3 Snapshot voter concentration (`Nakamoto = 1`) `[E-139f8d41b17b]` & `117.0 bps` $250k sell slippage (`$1M BOOK_EXHAUSTED`) `[E-031b87c7ae68]`; Judge emits `CRUX-1` (governance centralization vs protocol fee resilience) and `protocol_net_revenue_ratio` forecast (`p_model: 0.68`, `p_baseline: 0.54`).
    2. **Hyperliquid (`hyperliquid:l1`)** — Blue cites `$126,300,433.00` 30d fees (`$1.52B` annualized) `[E-f847478c796f]` & `$7,081,628,323.00` net deduplicated TVL `[E-0e9e2ad3f374]`; Red cites Arbitrum `Bridge2` single-chain USDC custody concentration `[E-58d8389de7bc]` & thin `$162,830.00` ±2% spot depth (`250k BOOK_EXHAUSTED`) `[E-71cda64d91c9]`; Judge emits `CRUX-1` (fee dominance vs bridge/orderbook liquidity fragility) and `relative_return_threshold` forecast (`p_model: 0.61`, `p_baseline: 0.50`).
    3. **Pendle (`eip155:1`)** — Blue cites `$593,501,721.00` net deduplicated TVL vs `$265.68M` FDV `[E-a5c6b2c2adf6]` & immutable non-proxy ERC-20 `[E-e95c95f78109]`; Red cites `23.1%` excluded double-counted/borrowed TVL `[E-a5c6b2c2adf6]` & severe `1157.4 bps` $250k sell slippage (`$133,883.99` ±2% depth) `[E-65065b773aff]`; Judge emits `CRUX-1` (yield-tokenization TVL stickiness vs thin exit depth) and `protocol_net_revenue_ratio` forecast (`p_model: 0.44`, `p_baseline: 0.52`).
    4. **PYUSD Solana (`solana:mainnet-beta`)** — Blue cites tight `$1.0004` peg & `9.3 bps` $250k sell impact across `$865,890.24` ±2% depth (`ELR 0.9991`) `[E-db6ea546c97f]`; Red cites Token-2022 `8` active extensions with BOTH `mint_authority_active=true` AND `freeze_authority_active=true` at slot `479247225` `[E-464e403ce109]` plus `[UNVERIFIED]` fee telemetry `[E-be53504a6f80]`; Judge emits `CRUX-1` (institutional liquidity vs issuer freeze/mint control plane) and `contract_control_plane_state` forecast (`p_model: 0.89`, `p_baseline: 0.80`).
  - **Clickable `[E-...]` Evidence Chips:** Every `[E-xxxxxxxxxxxx]` button inside Blue Bench, Red Bench, and Judge Verdict toggles an inline **Receipt Provenance Drawer** (`AnimatePresence`) showing exact `receipt_id`, `verifier_name`, `source_id`, `status`, pinned `block_or_bar_ts`, `raw_payload_sha256` prefix, and `extracted_metrics`.
  - **Typed `CruxForecastContract` Preview:** Clearly shows `contract_id`, `research_classification`, `oracle_template.template_id` (one of the 6 pinned JSON templates — zero custom string DSL), `unconditional_brier_inclusion: true`, `risk_watch_triggers` (`exempts_brier_resolution: false`), and cross-model provenance (`blue: deepseek-v3`, `red: deepseek-v3`, `judge: glm-5.3`).

### Section 5 — Interactive Contagion Graph & 4-Regime Stress Simulator
- **Component:** `landing/src/components/ContagionStressLab.tsx` (`@frontend-labs`)
- **Anchor:** `#risk`
- **Shot Direction:**
  - *Purpose:* Expose hidden systemic DeFi coupling (DuckDB recursive CTEs in `<10ms`) alongside deterministic exact-Decimal tokenomics stress testing (`src/crux/ratchet/contagion_graph.py` + `simulator.py`).
  - *Hero:* Dual-panel interactive lab (Left: SVG Directed Blast-Radius Graph; Right: 4-Regime Stress Simulator with live unlock slider).
  - *Support:* Origin selector pills, dependency type legend, regime selector tabs, and `CalcReceipt` badge.
  - *Texture:* Subtle animated directional stroke dash along active blast-radius edges (`linear`, slow drift, disabled under reduced motion).
- **Interactive Spec:**
  - **Left Panel — Recursive Contagion Blast-Radius Graph:**
    - Hydrated from `data.contagion.edges` (65 real mainnet edges from `DEFAULT_MAINNET_EDGES`).
    - Curated, clean SVG topology displaying key systemic origins and core DeFi hubs (`oracle:chainlink`, `oracle:pyth`, `lido`, `etherfi`, `usdc-ethereum`, `wbtc-ethereum`, `ethena`, `eigenlayer`, `arbitrum`, `aave`, `compound`, `morpho`, `pendle`, `hyperliquid`, `maker-sky`, `curve`, `gmx`, `kamino`, `jupiter`).
    - Clicking any origin node (`Lido`, `Chainlink`, `USDC`, `WBTC`, `Ethena`, `EigenLayer`, `Arbitrum`) runs a real client-side recursive BFS/DFS matching `ContagionGraph.query_blast_radius(max_hops=4, min_compounded_exposure=0.15)`:
      - Illuminates active origin (Rose), Hop-1 exposed targets (Amber/Rose proportional to weight), and Hop-2 cascaded targets (Cyan/Amber).
      - Displays ranked blast-radius table: `Target Protocol`, `Hop`, `Compounded Exposure`, `Dependency Path`, and `Dependency Type` (`oracle`, `collateral_lst_lrt`, `stablecoin_backing`, `bridge_custody`, `governance_yield`).
      - Displays telemetry chip: `DuckDB Recursive CTE · 65 Edges · ~5.1ms`.
  - **Right Panel — Deterministic 4-Regime Stress Simulator:**
    - Protocol selector (`Aave`, `Hyperliquid`, `Pendle`) with real vault baseline metrics (`net_deduplicated_tvl_usd`, `fees_30d_usd`, `cex_depth_plus_minus_2pct_usd`, `sell_impact_250k_bps`).
    - Interactive **Monthly Unlock Overhang Slider**: `$1M` to `$50M` (step `$1M`, default `$5M`, `horizon = 90d`, `sell_through_rate = 0.35`).
    - 4 Clickable Regime Cards (`layoutId="stress-regime-pill"`), implementing the **EXACT** `src/crux/ratchet/simulator.py` coefficients:
      1. `Base Case` (`fees × 1.00`, `tvl × 1.00`, `unlock × 1.00`, `depth × 1.00`)
      2. `Adverse Unlock Overhang` (`fees × 0.80`, `tvl × 0.85`, `unlock × 1.60`, `depth × 0.75`)
      3. `Liquidity Crunch (BTC -30%)` (`fees × 0.55`, `tvl × 0.65`, `unlock × 1.30`, `depth × 0.45`)
      4. `Severe Reflexive (BTC -50%)` (`fees × 0.30`, `tvl × 0.40`, `unlock × 2.00`, `depth × 0.25`)
    - Nonlinear orderbook cliff rule directly from `simulator.py`: if `proj_unlock_sell > depth_2pct * d_mult * 3`, multiply `stress_slip` by `1.75`.
    - Solvency flag directly from `simulator.py`: `REFLEXIVE_RISK` if `net_flow < 0 && stress_slip >= 300`, `PRESSURED` if `net_flow < 0 || stress_slip >= 150`, else `RESILIENT`.
    - Animated precision metric bars (`0.4s`, `EASE_ENTER`, `0%` overshoot) + deterministic `CalcReceipt` badge (`C-...`).

### Section 6 — 24/7 Tier-0 Watchdog + Alpha Scanner + Prospective Shadow Ratchet
- **Component:** `landing/src/components/WatchdogRatchetSection.tsx` (`@frontend-labs`)
- **Anchor:** `#watchdog`
- **Shot Direction:**
  - *Purpose:* Prove how Crux stays silent on market noise (`$0 LLM`, `>97%` suppression), locks high-conviction multi-engine setups forward-only, and refuses to promote model/prompt changes without passing strict out-of-sample statistical gates.
  - *Hero:* Dual-column proof: Interactive Watchdog Materiality Filter (Left) & Shadow Ratchet Calibration Gate (Right).
  - *Support:* BTC Macro-Beta toggle (`BTC -4.2%`), Challenger State toggle (`Pending Gate` vs `Promoted`), Alpha Opportunity Scorer strip.
  - *Restraint:* Numbers settle monotonically (`0%` overshoot); suppressed rows dim cleanly (`opacity: 0.45`) rather than jittering off screen so users can inspect exact suppression reason codes.
- **Interactive Spec:**
  - **Left Panel — 24/7 Tier-0 Watchdog Filter (`src/crux/daemon/filter_pipeline.py`) & Alpha Scorer (`src/crux/opportunities/scorer.py`):**
    - Interactive Toggle: **`BTC Macro-Beta Filter (BTC -4.2%, β = 1.2)`** (`Active` vs `Bypassed`) so visitors watch correlated beta noise flip from `ADMITTED (NOISE)` to `SUPPRESSED · MACRO_BETA_EXPLAINED (excess 0.44% < 5.0%)`!
    - 5 Authentic `WatchEvent` rows with live disposition badges:
      - `aave · economics_tvl`: TVL `-4.6%` during `BTC -4.2%` -> `SUPPRESSED (MACRO_BETA_EXPLAINED)` when toggle ON.
      - `uniswap · supply_flow`: `Coinbase Prime -> Binance Hot` `$18.4M` -> `SUPPRESSED (CEX_CUSTODIAN_INTERNAL_SWEEP)`.
      - `lido · exit_liquidity`: `Z = 1.84 < 3.00` -> `SUPPRESSED (BELOW_MATERIALITY_Z)`.
      - `pendle · exit_liquidity`: Depth drop `-14.8%`, `Z = 4.32`, excess `9.76%` -> `ADMITTED -> Gate D2 Wiki Patch + Delta Brief`.
      - `pyusd-solana · solana_mint`: Control-plane authority event (`is_security_critical=true`) -> `ADMITTED (SECURITY_CRITICAL_BYPASS -> Blind Court)`.
    - Bottom strip summarizing **0–100 Decimal Alpha Opportunity Scorer**: 3 engines (`HL Whales`, `Fee Breakouts`, `Gov Catalysts`), Forensic Trap Filter (`-25 pts` EOA admin / active mint), forward-only `Score >= 70` auto-lock into `HashChainLedger` (`OPPORTUNITY_COMMIT`), and `Score >= 80` alert cap (`<= 3/day`).
  - **Right Panel — Scoreboard & Prospective Shadow Ratchet (`scoring.py` + `stats_gate.py`):**
    - Toggle (`layoutId="ratchet-state"`): **`Shadow Candidate (Blocked — Early Sample)`** vs **`Shadow Candidate (Approved for Human PR)`**.
    - Displays exact **Murphy (1973) Decomposition** identity: `Brier = Reliability − Resolution + Uncertainty` (with exact numerical identity preserved in both states!).
    - Displays the 5 hard promotion gates from `evaluate_candidate_promotion()`:
      1. `Kish N_eff >= 40.0` (cluster-adjusted across protocols)
      2. `Challenger BSS > +0.08` (and strictly beats Champion)
      3. `10-Bin ECE < 0.05`
      4. `Deflated Sharpe Ratio (DSR) >= 0.95` (penalizing cumulative `N_trials`)
      5. `Gate V5.2 Factor-Beta Audit`: BTC variance share `<= 60%` & positive headline-ablated BSS
    - Shows outcome banner: `BLOCKED (Forward-Only Accumulation)` (amber) vs `APPROVED -> Draft Meta-Postmortem Human PR` (emerald, explicit note: *Never silent self-mutation*).

### Section 7 — Hardened Air-Gapped Security Boundary (`V3.1 / V3.3 / V3.5`)
- **Component:** `landing/src/components/SecurityBoundary.tsx` (`@frontend-core`)
- **Anchor:** `#security`
- **Shot Direction:**
  - *Purpose:* Present Crux's defense-in-depth architecture with fortress-grade clarity—zero marketing vagueness, exact invariants tested by `tests/security/` and `--self-test`.
  - *Hero:* Interactive Architectural Boundary Schematic showing the physical separation between **Host / External Proxy Plane** (holds API keys, enforces SSRF/x402/write-RPC blocks) and **Air-Gapped Sandbox Container** (`--network=internal`, `/vault:ro`, zero secrets).
  - *Support:* 6 clickable defense-layer cards (`layoutId="security-layer-pill"`) highlighting the corresponding zone on the schematic.
  - *Restraint:* High architectural stillness; active zone illuminates via crisp border + subtle semantic accent (`0.4s`), zero flashing alarms.
- **Interactive Spec — 6 Real Defense Layers:**
  1. **Air-Gapped Network (`Gate V3.1`)** — `--network=internal`; direct internet egress physically blocked (`safe_http_get` egress probe fails closed in `--self-test`).
  2. **Kernel Read-Only Mounts (`Gate V3.3`)** — `/vault:ro` and `/app:ro` verified via kernel `ST_RDONLY` / `EROFS` probe; ephemeral `/out` write-only target.
  3. **Zero-Secret Sandbox (`24 Monitored Env Vars`)** — `FORBIDDEN_SECRET_ENV_VARS` verifies 22 secret/RPC/LLM/webhook keys + 2 sidecar/signer flags are completely absent inside the sandbox.
  4. **Read-Only Proxy, SSRF & x402 Spend Guard (`V3.1 / V6.1`)** — `403` on write RPCs (`eth_sendRawTransaction`) & cloud metadata SSRF (`169.254.169.254`); proxy-isolated `X402SpendGuard` caps micropayments at `<= $0.25/call`, `<= $5.00/day`, `<= $25.00` disposable wallet across 4 allow-listed HTTPS vendors.
  5. **Q1 Prompt-Injection Quarantine (`Gate V3.2 / V3.5`)** — `sanitize_untrusted_text()` strips HTML comments, `<script>`/`<svg>`, zero-width/bidi Unicode, Morse obfuscation, and imperative overrides; untrusted narrative is physically severed from code-executing verifiers.
  6. **Supply-Chain Tool Lock (`mcp-lock.json`)** — `fail_closed_on_schema_mismatch` SHA-256 pinning via `uv run crux mcp-lock` for `delphi-free-mcp` and `openbb-odp-mcp`.

### Section 8 — 50-Protocol Multi-Chain Canonical Vault Explorer + Closing CTA & CLI Quickstart
- **Components:**
  - `landing/src/components/VaultUniverseExplorer.tsx` (`@frontend-labs`, Anchor `#vault`)
  - `landing/src/components/FooterCta.tsx` (`@frontend-core`, Anchor `#quickstart`)
- **Shot Direction:**
  - *Purpose:* Prove scale and real-world breadth (all 50 non-cherry-picked protocols live from `GET /api/public/showcase`) before resolving into a calm, confident CLI + `/app` launchpad.
  - *Hero:* Filterable 50-protocol grid + interactive CLI Quickstart terminal block.
  - *Support:* Chain filter pills (`layoutId="vault-chain-pill"`), category filter + search input, protocol detail expansion drawer, CLI tab bar (`layoutId="cli-tab-pill"`).
  - *Restraint:* Show 12 protocol cards initially with a crisp **"Show All {N} Protocols"** toggle (and show all matching cards immediately when filtering/searching) so desktop scroll depth stays tight and readable while every one of the 50 protocols is inspectable.
- **Interactive Spec (`VaultUniverseExplorer.tsx`):**
  - Chain pills with dynamic counts from `data.chains`: `All`, `Ethereum`, `Solana`, `Arbitrum`, `Optimism`, `Base`, `Hyperliquid`.
  - Category select dropdown (populated from `data.categories`) + instant text search (matches `name`, `slug`, `category`, `token_address`).
  - Live data status badge: `Live Vault API` (emerald when `isLive === true`) or `Verified Snapshot` (cyan when fallback).
  - Clicking any protocol card smoothly expands/selects an inline forensic card showing full canonical `chain_id`, copyable checksum/Base58 `token_address`, `expected_decimals`, verified vs total receipt ratio, latest `[E-...]` chip, key metrics (`fees_30d_usd`, `net_tvl_usd`, `sell_impact_250k_bps`, `is_upgradeable_proxy` / `mint_authority_active`), and a direct **`Inspect in Cockpit →`** link (`/app`).
- **Interactive Spec (`FooterCta.tsx`):**
  - **Interactive CLI Quickstart Tabs** (`layoutId="cli-tab"`):
    1. `Audit` (`uv sync --extra dev` / `uv run crux list` / `uv run crux audit aave` / `uv run crux verify-vault`)
    2. `Blind Court` (`uv run crux court aave` / `uv run crux verify-ledger` / `uv run crux score`)
    3. `24/7 Watchdog` (`uv run crux watch --once` / `uv run crux contagion --top` / `uv run crux simulate aave --monthly-unlock-usd 5000000`)
    4. `Air-Gapped Docker` (`docker compose -p crux-selftest -f docker/docker-compose.yml up -d data-proxy` / `... run --rm sandbox --self-test` / `... run --rm sandbox --audit aave`)
    5. `Cockpit` (`uv run crux dashboard --host 127.0.0.1 --port 8080`)
  - One-click **Copy Command** button with crisp `0.2s` checkmark confirmation.
  - **Closing Editorial CTA:** High-contrast calm obsidian closing frame with primary **`Launch Intelligence Cockpit →`** (`/app`) button, secondary **`Inspect Vault`** (`#vault`), and clear non-advisory footer note (*Crux v2 emits impersonal, receipt-backed forensic telemetry and unconditionally scored forecasts—never personalized trade-sizing or execution directives*).

---

## 4. Shared Backend & Routing Contract

### 4.1 FastAPI Routes & Auth Boundary (`@backend`)

| Route | Behavior | Auth (`CRUX_AUTH_ENABLED=1`) | Public Readonly (`CRUX_PUBLIC_READONLY=1`) |
|---|---|---|---|
| `GET /` | Serves `src/crux/dashboard/static/landing/index.html` (clean HTML fallback if bundle not built yet) | **Publicly allowed** | Allowed |
| `GET /landing-assets/{asset_path:path}` | Safely serves static files from `src/crux/dashboard/static/landing/` with strict `resolve().is_relative_to(landing_dir)` path-traversal protection (`404` on traversal/missing) | **Publicly allowed** | Allowed |
| `GET /api/public/showcase` | Read-only public showcase JSON (schema in §4.2 below) | **Publicly allowed** | Allowed |
| `GET /app` | Serves existing Crux Intelligence Cockpit (`src/crux/dashboard/static/index.html`) | Protected -> redirects to `/login?next=/app` | Allowed |
| `GET /dashboard` | `302` Redirect to `/app` | Protected or redirects to `/app` | Allowed |
| `GET /login` & `POST /api/auth/login` | After successful login, redirect to validated safe relative `next` param defaulting to `/app`; include subtle `← Back to Overview` link to `/` | Public | Public |

- **Cockpit Topbar Link (`src/crux/dashboard/static/index.html`):** Add one crisp, unobtrusive link (`href="/"`, label `Overview` or `← Overview`) in `.topbar-left` or `.topbar-right` without altering cockpit layout or tabs.

### 4.2 Exact JSON Schema: `GET /api/public/showcase`

**Security & Privacy Invariant:** Read-only, zero secrets, zero private user state (no portfolio, no journal, no `.env` values, no absolute host filesystem paths). If cached in-memory, cache MUST be scoped to the `create_dashboard_app(...)` instance (never module-global) so unit tests with isolated temporary `vault_dir` fixtures always return deterministic data.

```json
{
  "schema_version": 1,
  "generated_at_utc": "2026-12-16T18:36:20Z",
  "telemetry": {
    "protocol_count": 50,
    "chain_count": 6,
    "total_receipt_count": 421,
    "verified_receipt_count": 381,
    "unverified_receipt_count": 40,
    "contagion_edge_count": 65,
    "ledger_entry_count": 0,
    "ledger_chain_valid": true,
    "oracle_template_count": 6,
    "stripped_secret_count": 24
  },
  "chains": [
    { "chain_id": "eip155:1", "label": "Ethereum", "count": 34 },
    { "chain_id": "solana:mainnet-beta", "label": "Solana", "count": 11 },
    { "chain_id": "eip155:42161", "label": "Arbitrum", "count": 2 },
    { "chain_id": "eip155:10", "label": "Optimism", "count": 1 },
    { "chain_id": "eip155:8453", "label": "Base", "count": 1 },
    { "chain_id": "hyperliquid:l1", "label": "Hyperliquid", "count": 1 }
  ],
  "categories": [
    { "category": "dex", "count": 7 },
    { "category": "lending", "count": 5 }
  ],
  "featured_receipts": [
    {
      "slug": "aave",
      "protocol_name": "Aave",
      "chain_id": "eip155:1",
      "chain_label": "Ethereum",
      "receipt_id": "E-d517ac993ce8",
      "verifier_name": "protocol_economics_audit.py",
      "source_id": "defillama_free:summary_fees",
      "status": "VERIFIED",
      "block_or_bar_ts": "2026-12-10T09:50:44Z",
      "observed_at_utc": "2026-12-10T09:50:44Z",
      "raw_payload_sha256": "a842f4df61d667a9986a...",
      "extracted_metrics": {
        "fees_24h_usd": "1003488.00",
        "fees_30d_usd": "84109066.00",
        "annualized_fees_usd": "1009308792.00",
        "revenue_30d_usd": "18909968.00",
        "revenue_to_fees_pct": "22.5"
      }
    }
  ],
  "contagion": {
    "edge_count": 65,
    "dependency_types": {
      "oracle": 15,
      "collateral_lst_lrt": 25,
      "stablecoin_backing": 14,
      "bridge_custody": 7,
      "governance_yield": 2,
      "dex_liquidity": 2
    },
    "edges": [
      {
        "source_node": "oracle:chainlink",
        "target_protocol": "aave",
        "dependency_type": "oracle",
        "exposure_weight": 0.95,
        "evidence_note": "Primary Aave V3 price feed oracle"
      }
    ]
  },
  "protocols": [
    {
      "slug": "aave",
      "name": "Aave",
      "category": "lending",
      "tier": "major_evm",
      "chain_id": "eip155:1",
      "chain_label": "Ethereum",
      "token_address": "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9",
      "expected_decimals": 18,
      "is_lst_lrt": false,
      "verified_receipts": 56,
      "total_receipts": 59,
      "latest_receipt_id": "E-031b87c7ae68",
      "latest_observed_utc": "2026-12-11T17:31:53Z",
      "highlights": {
        "net_tvl_usd": null,
        "fees_30d_usd": "84109066.00",
        "sell_impact_250k_bps": "117.0",
        "mid_price_usd": "89.1700",
        "is_upgradeable_proxy": "true",
        "mint_authority_active": null
      }
    }
  ]
}
```

#### Backend Selection Rules for `featured_receipts` & `protocols`
- `featured_receipts`: Target slugs `["aave", "hyperliquid", "pendle", "pyusd-solana"]` (skip gracefully if a test fixture vault omits any). For each slug, pick the newest `VERIFIED` receipt preferring `solana_mint_authority_audit.py` for `pyusd-solana` and `protocol_economics_audit.py` (with `fees_30d_usd` or `net_deduplicated_tvl_usd`) for EVM/Hyperliquid slugs, falling back to the newest `VERIFIED` receipt for that slug. Keep at most 8 keys in `extracted_metrics` per featured receipt (string values only).
- `protocols`: Iterate `load_registry(vault_dir)` in registry order; populate `chain_label` via `friendly_chain_name(entry.chain_id)`; compute `verified_receipts`, `total_receipts`, `latest_receipt_id`, `latest_observed_utc`, and `highlights` via `load_protocol_receipts` / `latest_metric` (all highlight fields `string | null`, never raw floats).
- `telemetry.ledger_entry_count` & `telemetry.ledger_chain_valid`: Call `HashChainLedger(ledger_path).verify_chain()` wrapped in `try/except LedgerTamperError` (if missing/empty -> `0`, `true`; if tampered -> `0`, `false`).
- `telemetry.stripped_secret_count`: `len(FORBIDDEN_SECRET_ENV_VARS)` (`24`).
- `telemetry.oracle_template_count`: `6` (pinned JSON oracle templates in `src/crux/schemas/forecast.py`).
- `contagion`: Build `ContagionGraph(":memory:")`, call `ingest_vault_shared_admins(vault_dir)`, serialize all rows from `contagion_edges` ordered deterministically by `(source_node, target_protocol, dependency_type)`.

---

## 5. Shared Frontend Contracts (`@frontend-core` <-> `@frontend-labs`)

### 5.1 Vite Build & Asset Path Contract
- `landing/vite.config.ts`:
  - `base: "/landing-assets/"`
  - `build.outDir: "../src/crux/dashboard/static/landing"`
  - `build.emptyOutDir: true`
  - `server.proxy: { "/api": "http://127.0.0.1:8080", "/app": "http://127.0.0.1:8080" }`

### 5.2 Shared TypeScript Interfaces (`landing/src/data/showcaseData.ts`)

```ts
export interface ShowcaseTelemetry {
  protocol_count: number;
  chain_count: number;
  total_receipt_count: number;
  verified_receipt_count: number;
  unverified_receipt_count: number;
  contagion_edge_count: number;
  ledger_entry_count: number;
  ledger_chain_valid: boolean;
  oracle_template_count: number;
  stripped_secret_count: number;
}

export interface ShowcaseChainSummary {
  chain_id: string;
  label: string;
  count: number;
}

export interface ShowcaseCategorySummary {
  category: string;
  count: number;
}

export interface FeaturedReceipt {
  slug: string;
  protocol_name: string;
  chain_id: string;
  chain_label: string;
  receipt_id: string;
  verifier_name: string;
  source_id: string;
  status: "VERIFIED" | "UNVERIFIED";
  block_or_bar_ts: string;
  observed_at_utc: string;
  raw_payload_sha256: string;
  extracted_metrics: Record<string, string>;
}

export interface ContagionEdgeItem {
  source_node: string;
  target_protocol: string;
  dependency_type:
    | "oracle"
    | "collateral_lst_lrt"
    | "stablecoin_backing"
    | "bridge_custody"
    | "shared_multisig"
    | "governance_yield"
    | "dex_liquidity"
    | string;
  exposure_weight: number;
  evidence_note: string;
}

export interface ContagionSummary {
  edge_count: number;
  dependency_types: Record<string, number>;
  edges: ContagionEdgeItem[];
}

export interface ShowcaseProtocolHighlights {
  net_tvl_usd: string | null;
  fees_30d_usd: string | null;
  sell_impact_250k_bps: string | null;
  mid_price_usd: string | null;
  is_upgradeable_proxy: string | null;
  mint_authority_active: string | null;
}

export interface ShowcaseProtocol {
  slug: string;
  name: string;
  category: string;
  tier: string;
  chain_id: string;
  chain_label: string;
  token_address: string;
  expected_decimals: number | null;
  is_lst_lrt: boolean;
  verified_receipts: number;
  total_receipts: number;
  latest_receipt_id: string | null;
  latest_observed_utc: string | null;
  highlights: ShowcaseProtocolHighlights;
}

export interface ShowcasePayload {
  schema_version: number;
  generated_at_utc: string;
  telemetry: ShowcaseTelemetry;
  chains: ShowcaseChainSummary[];
  categories: ShowcaseCategorySummary[];
  featured_receipts: FeaturedReceipt[];
  contagion: ContagionSummary;
  protocols: ShowcaseProtocol[];
}

export interface ShowcaseHookResult {
  data: ShowcasePayload;
  isLive: boolean;
  isLoading: boolean;
  error: string | null;
}

export interface LabSectionProps {
  data?: ShowcasePayload;
  isLive?: boolean;
}
```

### 5.3 Shared Motion Exports (`landing/src/motion/`)

- **`landing/src/motion/tokens.ts`** MUST export:
  - `EASE_ENTER = [0.22, 1, 0.36, 1] as const`
  - `EASE_EXIT = [0.4, 0, 1, 1] as const`
  - `BASE_UNIT = 0.4`
  - `DURATION = { micro: 0.2, enter: 0.4, macro: 0.8, ambient: 12.0 } as const`
  - `STAGGER = 0.06`
  - `HOLD = { beat: 0.3, metric: 0.5 } as const`
  - `TRAVEL = { sm: 8, md: 16, lg: 24 } as const`
  - `SCALE_ENTER = 0.96`
  - `VIEWPORT_ONCE = { once: true, amount: 0.16 } as const`
  - `TRANSITION_MICRO = { duration: DURATION.micro, ease: EASE_ENTER } as const`
  - `TRANSITION_ENTER = { duration: DURATION.enter, ease: EASE_ENTER } as const`
  - `TRANSITION_MACRO = { duration: DURATION.macro, ease: EASE_ENTER } as const`
  - `TRANSITION_EXIT = { duration: DURATION.micro, ease: EASE_EXIT } as const`

- **`landing/src/motion/primitives.tsx`** MUST export:
  - `Reveal` (`{ children, delay?, y?, className? }`)
  - `StaggerGroup` (`{ children, className?, delayChildren? }`)
  - `StaggerItem` (`{ children, className?, y? }`)
  - `PrecisionCard` (`{ children, className?, active?, interactive? }`)
  - `AnimatedMetric` (`{ value: number, format: (n: number) => string, duration?: number, className?: string }`)
  - `SectionHeader` (`{ eyebrow: string, title: string, accent?: string, description: string, className? }`)

### 5.4 Component Export & Composition Contract

| File | Owner | Required Named Export & Signature |
|---|---|---|
| `landing/src/components/Navbar.tsx` | `@frontend-core` | `export function Navbar({ data, isLive }: { data: ShowcasePayload; isLive: boolean })` |
| `landing/src/components/HeroSection.tsx` | `@frontend-core` | `export function HeroSection({ data, isLive }: { data: ShowcasePayload; isLive: boolean })` |
| `landing/src/components/PipelineExplorer.tsx` | `@frontend-core` | `export function PipelineExplorer({ data }: { data: ShowcasePayload })` |
| `landing/src/components/BlindCourtLab.tsx` | `@frontend-labs` | `export function BlindCourtLab({ data, isLive }: LabSectionProps)` |
| `landing/src/components/ContagionStressLab.tsx` | `@frontend-labs` | `export function ContagionStressLab({ data, isLive }: LabSectionProps)` |
| `landing/src/components/WatchdogRatchetSection.tsx` | `@frontend-labs` | `export function WatchdogRatchetSection({ data, isLive }: LabSectionProps)` |
| `landing/src/components/SecurityBoundary.tsx` | `@frontend-core` | `export function SecurityBoundary({ data }: { data: ShowcasePayload })` |
| `landing/src/components/VaultUniverseExplorer.tsx` | `@frontend-labs` | `export function VaultUniverseExplorer({ data, isLive }: LabSectionProps)` |
| `landing/src/components/FooterCta.tsx` | `@frontend-core` | `export function FooterCta({ data }: { data: ShowcasePayload })` |

*(Each `@frontend-labs` component accepts optional `data` / `isLive` from `App.tsx` and defaults internally to `FALLBACK_SHOWCASE` if omitted, avoiding duplicate network calls while remaining standalone-testable.)*

---

## 6. Pre-Render & QA Direction Checklist (`@verifier` Gate)

Every item below MUST pass before sign-off:
- [ ] Single tone cell (**Calm + Sharp**) honored across all 8 sections—zero toy springs, zero overshoot on numbers/metrics, zero purple AI gradients.
- [ ] `<= 2` UI easing curves (`EASE_ENTER = [0.22, 1, 0.36, 1]`, `EASE_EXIT = [0.4, 0, 1, 1]`) used across `landing/src/motion/*` and all components; no stray default CSS `ease` or bouncy springs.
- [ ] All UI durations are exact multiples of `BASE_UNIT = 0.4s` (`0.2s`, `0.4s`, `0.8s`).
- [ ] Grouped reveals use `60ms` stagger and `<= 24px` travel; hold discipline `>= 0.3s` (`>= 0.5s` on metrics).
- [ ] `<MotionConfig reducedMotion="user">` wraps the entire app and `useReducedMotion()` guards custom numeric/SVG motion.
- [ ] Zero console errors, zero HTTP `>= 400`, zero horizontal scroll overflow at `1440x900` AND `390x844`.
- [ ] Live FastAPI server serves `/` (built landing page), `/landing-assets/*` (path-traversal protected), `/api/public/showcase` (real 50-protocol vault, zero secrets), `/app` (existing cockpit with `← Overview` link back to `/`), and `/dashboard` (`302 -> /app`).
- [ ] All 8 interactive surfaces verified live in Playwright against the real FastAPI server (NOT fixtures only).

---

## 7. Round 2 — Human-First UX, Clarity & Luxury Visual Elevation Spec

> **Trigger:** Direct user review of live `http://127.0.0.1:8080/` requested making the page *significantly better, friendlier, and instantly understandable* for everyday crypto investors, traders, and newcomers—elevating it from "crisp dark developer docs" to a **Fey.com / Linear / Stripe Press flagship product page**.
> **Hard Locks Preserved:** ZERO changes to `@backend` (`GET /api/public/showcase` stays identical), ZERO changes to component file ownership (`@frontend-core` vs `@frontend-labs`), ZERO purple/violet AI gradients, and **100% compliance with §2 Locked Motion Spec** (`EASE_ENTER = [0.22, 1, 0.36, 1]`, `EASE_EXIT = [0.4, 0, 1, 1]`, `BASE_UNIT = 0.4s`, `0%` bounce/overshoot, `<MotionConfig reducedMotion="user">`).

### 7.1 Plain-English First + Progressive Disclosure ("Under the Hood" Pattern)

- **5-Second Clarity Rule:** Any visitor landing on `/` MUST understand what Crux does, why it protects them from AI guesswork, and how to open `/app` within 5 seconds—**before** seeing internal gate codes, model IDs, Python filenames, or cryptographic jargon.
- **~40% Text Density Cut:** Max 14 words per section subtitle (≤ 2 short lines). Max 2–3 crisp human bullets per card. Replace raw code walls with scannable verdict badges, human percentages, and friendly interactive prompts (`"Try toggling below"`, `"Pick a crash scenario"`).
- **Mandatory Surface-to-Drawer Jargon Translation Table:**

| Keep OFF the Front Surface (Move to `"Under the Hood"` / `"Inspect Technical Proof"`) | Use on the Main Human Surface Instead |
|---|---|
| `Gate D2 / V1.1 / V1.3 / V4.1` | `Hallucination Blocker` · `Auto-Verified` · `Fact-Checked` |
| `src/crux/...`, `protocol_economics_audit.py`, `crux-vault/registry.yaml` | `Live On-Chain Check` · `Blockchain Fee & Revenue Audit` |
| `EIP-1967 PoolInstance proxy (0x8787...)` | `Upgradeable Smart Contract` (full address inside expandable proof) |
| `117.0 bps` / `819.0 bps` standalone | `1.17% price impact` / `8.19% slippage` (keep `117 bps` as quiet secondary mono) |
| `DuckDB Recursive CTE · Cumulative Weight` | `Domino-Effect Map` · `10 Connected Protocols Exposed` |
| `FinCom Disagree-or-Commit` · `deepseek-v4-1-flash-uncensored` · `glm-5-3-flash-uncensored` | `Bull Case` · `Bear Case` · `Independent Judge Verdict` (model IDs in `"Inspect Technical Contract"`) |
| `Murphy Brier / BSS / ECE / Kish N_eff / DSR` | `Honest Accuracy Scoreboard` (`Independent Calls`, `Edge vs. Market Odds`, `Calibration Accuracy`) + expandable `"Statistical Gate Details"` |
| `--network=internal`, `ST_RDONLY/EROFS`, `FORBIDDEN_SECRET_ENV_VARS`, `X402SpendGuard` | `Runs Privately on Your Machine` · `Zero Keys Exposed` · `Read-Only Blockchain Checks` (schematic inside `"Inspect Air-Gapped Sandbox Architecture"`) |
| `59/59 rcpts` · `Hydrated Live via /api/public/showcase` | `59 verified checks` · `Live Vault Data` |
| `Launch Intelligence Cockpit` | `Open Crux App →` (links cleanly to `/app`) |

### 7.2 Luxury Obsidian Visual Elevation (Breaking Flat Card Monotony)

Move away from uniform dark `#0c1018` boxes inside boxes toward **Fey.com / Linear architectural depth** (strictly within Obsidian + surgical emerald/cyan/amber/rose — ZERO purple/violet):

1. **Four-Tier Surface Hierarchy (in `landing/src/styles/index.css`):**
   - **Void Canvas (`#06080d`):** Deeper obsidian canvas with generous section breathing room (`py-24 lg:py-32`).
   - **Focal Stage Surface (`.stage-surface`):** Luxury obsidian glass for flagship interactive demos (Hero Comparison, Blind Trial, Crash Simulator, Closing CTA): `background: linear-gradient(180deg, rgba(16, 22, 34, 0.90) 0%, rgba(9, 13, 21, 0.96) 100%)`, crisp top specular catchlight `box-shadow: inset 0 1px 0 0 rgba(255, 255, 255, 0.13), 0 28px 70px -24px rgba(0, 0, 0, 0.78)`, border `1px solid rgba(255, 255, 255, 0.10)`.
   - **Architectural Stage Spotlights (`.spotlight-emerald`, `.spotlight-cyan`):** Subtle, diffused radial stage lighting (`radial-gradient(ellipse 60% 45% at 50% 0%, rgba(16, 185, 129, 0.10) 0%, transparent 72%)` or `rgba(56, 189, 248, 0.09)`) positioned strictly behind the Hero interactive card, Blind Trial Verdict, and Closing CTA. Never garish, never purple.
   - **Quiet Editorial Surfaces:** Steps, safety promises, and secondary metric strips use airy borderless or ultra-thin `rgba(255,255,255,0.06)` dividers with `p-6 lg:p-8` padding. **Maximum nesting depth: 2 containers** (Stage -> Inner Panel; eliminate box-in-box-in-box clutter).
2. **Primary CTA Elevation:** Luminous alabaster primary buttons (`bg-[#eef2f8] text-[#06080d] font-semibold`) with crisp hover lift via specular shadow (`hover:bg-white hover:shadow-[0_0_28px_-6px_rgba(16,185,129,0.40)]`, `0.2s` `EASE_ENTER` — zero bouncy scale).
3. **Human Verdict Meters & Interactive Cues:**
   - Standardize friendly status pills across labs: `Resilient` / `Normal` / `Verified` (emerald), `Watch Liquidity` / `Under Pressure` (amber), `High Risk` / `Liquidity Cliff` / `Blocked` (rose).
   - Place a single subtle interactive affordance hint (small semantic dot + concise italic/sans cue, e.g. `"Try switching between Typical AI and Crux"`) directly above interactive controls so visitors immediately feel invited to click.
4. **Shared Progressive Disclosure Drawer (`ExpandableProof` in `landing/src/motion/primitives.tsx`):**
   - `@frontend-core` exports a reusable `ExpandableProof` component (`{ label: string; badge?: string; defaultOpen?: boolean; children: ReactNode; className?: string }`) using an accessible `<button type="button" aria-expanded={open}>`, rotating chevron (`0.2s` `EASE_ENTER`), and clean reveal (`DURATION.enter`, `TRAVEL.sm`, `0` under `useReducedMotion()` — NO `AnimatePresence mode="wait"`!).
   - Both `@frontend-core` and `@frontend-labs` use `ExpandableProof` for every `"Under the Hood"` / `"Inspect Technical Proof"` / `"Statistical Gate Details"` / `"For Developers: CLI"` drawer so disclosure feels crafted by one hand.

### 7.3 Section-by-Section Human-First Redesign Blueprint

#### Section 1 — Sticky Minimal Glass Navbar (`Navbar.tsx` · `@frontend-core`)
- **Friendly Nav Links (5 crisp items):** `How It Works` (`#pipeline`), `Bull vs. Bear` (`#court`), `Crash Simulator` (`#risk`), `Smart Alerts` (`#watchdog`), `50 Tokens` (`#vault`).
- **Live Telemetry Pill:** Compact emerald status dot + `{protocol_count} Live Tokens` (clean, human, zero raw jargon).
- **Primary CTA:** `Open Crux App →` (`href="/app"`). Keep fixed `60px` height, `2px` hairline scroll progress bar, and clean mobile drawer.

#### Section 2 — Editorial Hero + "Normal AI vs. Crux" Live Comparison (`HeroSection.tsx` · `@frontend-core`)
- **Left Column (Understood in 5 Seconds):**
  - Eyebrow: `LIVE CRYPTO RESEARCH · ZERO MADE-UP NUMBERS`
  - Headline: *"Crypto research you can *actually verify*—before you trust it."* (`actually verify` in `--font-display` italic).
  - 2-line Subheadline: *"Ordinary AI chatbots guess numbers and miss hidden risks. Crux checks live blockchains first, blocks every unverified claim, and grades its own calls in public."*
  - CTAs: Primary **`Open Crux App →`** (`/app`) + Secondary **`See How It Works`** (`#pipeline`).
  - Clean 3-Pill Trust Strip (airy inline pills, replacing the heavy 4-box grid): `50 Live Protocols` · `Zero Made-Up Numbers` · `Private & Local`.
- **Right Column — Interactive `"Normal AI vs. Crux"` Stage Card (`.stage-surface` + subtle `.spotlight-emerald`):**
  - Cue: `"Compare a typical AI chatbot against Crux's live on-chain check"`
  - Token tabs (`layoutId="hero-token-pill"`): `Aave`, `Hyperliquid`, `Pendle`, `PYUSD`.
  - Mode Switch (`layoutId="hero-compare-mode"`): **`Crux Verified Report`** (default, emerald) vs **`Typical AI Chatbot`** (rose).
  - **`Typical AI Chatbot` View (Catches Hallucinations Red-Handed):**
    - Shows a realistic confident AI answer for the selected token with rose forensic callout underlines exposing exact fabrications against real vault truth:
      - *Aave:* Claims `"~$95M monthly fees and $2M+ deep orderbook"` → Caught: `Actual 30d fees: $84.11M (+13% overstated)` · `Actual ±2% depth: $366.6K (5.4× overstated)` · `Source: None`.
      - *Hyperliquid:* Claims `"Deep $5M spot liquidity with zero bridge dependencies"` → Caught: `Actual ±2% spot depth: $162.8K` · `Missed Arbitrum Bridge2 USDC custody` · `Source: None`.
      - *Pendle:* Claims `"$900M+ real TVL and instant <0.2% exit on $250K"` → Caught: `Real deduplicated TVL: $593.5M (23.1% double-counted)` · `Actual $250K slippage: 11.57%` · `Source: None`.
      - *PYUSD Solana:* Claims `"Immutable decentralized stablecoin with no admin keys"` → Caught: `Mint & Freeze authorities BOTH ACTIVE (Token-2022, 8 extensions)` · `Source: None`.
  - **`Crux Verified Report` View (Crystal-Clear Human Summary + Real Proof):**
    - Displays a clean **Human Verdict Pill** (e.g., Aave: `Strong Revenue · Watch Liquidity`; PYUSD: `Tight $1 Peg · Issuer Can Freeze`).
    - 3 crisp human metric tiles hydrated live from `data.featured_receipts` / `data.protocols` (e.g., `30-Day Fees`, `Protocol Revenue` / `Real TVL`, `$250K Exit Slippage` in `%`!).
    - Prominent clickable green **`Verified On-Chain · Inspect Proof ([E-...])`** pill (`aria-expanded`) that smoothly reveals the exact SHA-256 `EvidenceReceipt` drawer (`raw_payload_sha256` with copy button, pinned timestamp/block, verifier name, and the honest deterministic **"Check Receipt Integrity"** button!).

#### Section 3 — How Crux Works in 3 Simple Steps + Hallucination Blocker (`PipelineExplorer.tsx` · `@frontend-core`, `#pipeline`)
- **Header:** Eyebrow `HOW IT WORKS` · Headline *"Three safeguards between raw data and *your decisions*."* · Subtitle *"Crux pulls live blockchain numbers first so AI can analyze—never invent."*
- **Part A — Airy 3-Step Horizontal Flow** (generous spacing, clean icons, zero filenames or gate IDs):
  - `01` **Check Live Blockchains First** — Pulls real fees, contract admin controls, and live orderbook depth across 50 protocols before any AI writes a word.
  - `02` **Block Every AI Hallucination** — Automatically checks every dollar amount, percentage, and risk claim against saved proof. Anything unverified is blocked on the spot.
  - `03` **Grade Every Forecast Publicly** — Timestamps predictions in a tamper-proof record so you can see real accuracy—no deleting misses or hiding bad calls.
- **Part B — Interactive `"Try Breaking It: Hallucination Blocker"` Stage:**
  - Cue: `"Test what happens when an AI tries to exaggerate numbers"`
  - Clean 2-way toggle (`layoutId="gate-d2-toggle"`): **`Test Fake AI Claim`** (rose) vs **`Test Verified Claim`** (emerald).
  - Plain-English claim preview showing highlighted errors vs verified checks and an unmistakable verdict banner:
    - Fake mode: **`Blocked before publishing`** — `"AI claimed $95M fees (+13% too high) and invented a 0.45% slippage number with zero source."`
    - Verified mode: **`Approved to publish`** — `"Every figure matches live blockchain proof within 0.5% tolerance."`
- **Part C — `ExpandableProof`: `"Under the Hood: 5-Stage Forensic Pipeline & Gate D2 Rules"`** (collapsed by default):
  - Houses the interactive 5-stage engineering architecture (`Canonical Registry`, `Air-Gapped Sandbox`, `Deterministic Verifiers`, `Universal Gate D2 Linter` with exact `METRIC_DRIFT` / `UNCITED_METRIC` / `MISSING_UNVERIFIED_TAG` codes, and `SHA-256 Hash-Chained Ledger`).

#### Section 4 — AI Bull vs. Bear Trial (`BlindCourtLab.tsx` · `@frontend-labs`, `#court` — Signature Peak)
- **Header:** Eyebrow `AI BULL VS. BEAR TRIAL` · Headline *"Two AIs debate every token *blind*—so neither can bias the other."* · Subtitle *"One makes the best case for the token. One hunts for traps. An independent judge weighs only verified proof."*
- **Controls:** Token pills (`Aave`, `Hyperliquid`, `Pendle`, `PYUSD`) + luminous **`Run Blind Trial`** CTA + manual step indicators (`1. Blind Debate` · `2. Fact-Check` · `3. Judge Verdict`) + cue `"Pick a token or run the live trial"`.
- **Stage Layout (`.stage-surface` + subtle `.spotlight-cyan`):**
  - **Side-by-Side Blind Debate:**
    - Left: **Bull Case — Why it could win** (cyan top accent, 2–3 short plain-English bullets—no raw hex or model IDs—with clean green clickable `Verified Source` `[E-...]` chips).
    - Center: Clean vertical divider with lock badge **`Blind Wall · Zero Cross-Talk`** (`Neither side sees the other's argument`).
    - Right: **Bear Case — What could go wrong** (rose top accent, 2–3 short plain-English bullets with clickable `Verified Source` `[E-...]` chips).
  - **Fact-Check Strip (replaces dense Stage 2 jargon box):** Compact horizontal emerald bar: **`Fact-Checker Passed · Every number matched live blockchain receipts (0 claims dropped)`**.
  - **Independent Judge Verdict Banner (Spotlight focal point):**
    - **1-Sentence Plain-English Takeaway** in high-contrast primary ink.
    - **The Open Question** (plain-English disagreement where Bull & Bear genuinely differ—never forced fake consensus).
    - **30-Day Odds Meter:** Clean horizontal comparison bar (`Crux Estimate` vs `Market Baseline`) + 1-line plain-English yes/no forecast question.
    - **Clickable On-Chain Source Drawer:** Clicking any `[E-...]` chip opens the sleek inline cryptographic receipt inspector with copyable SHA-256 hash and exact metrics.
    - **`ExpandableProof`: `"Inspect Technical Contract & Cross-Model Provenance"`** (collapsed by default): Reveals exact model families (`DeepSeek` blind benches + `GLM-5.3` distinct-family judge), `CalcReceipt` stress flags, and the typed `CruxForecastContract` JSON (6 pinned oracle templates, zero trade-sizing directives).

#### Section 5 — Domino-Effect & Crash Simulator (`ContagionStressLab.tsx` · `@frontend-labs`, `#risk`)
- **Header:** Eyebrow `DOMINO-EFFECT & CRASH SIMULATOR` · Headline *"See what *breaks next* if one major protocol stumbles."* · Subtitle *"Click a real shock scenario to trace hidden DeFi connections and test how thin liquidity gets in a sell-off."*
- **1-Click Plain-English Scenario Preset Bar (top of lab, syncing BOTH panels!):**
  - Cue: `"Try clicking a crash scenario below"`
  - 4 Presets (`layoutId="crash-scenario-pill"`):
    1. **`If Lido stETH depegs`** → highlights `lido` origin + runs `Aave` under `Market Drop -30%` (`$5M` unlocks)
    2. **`If Chainlink stalls`** → highlights `oracle:chainlink` origin + runs `Aave` under `Severe Crash -50%` (`$15M` unlocks)
    3. **`If WBTC loses peg`** → highlights `wbtc-ethereum` origin + runs `Aave` under `Market Drop -30%` (`$10M` unlocks)
    4. **`If $35M unlocks hit Aave`** → highlights `lido` origin + runs `Aave` under `Heavy Unlocks` (`$35M` unlocks)
- **Left Panel — Domino-Effect Map:**
  - **1-Sentence Plain-English Impact Summary Banner** right above the SVG: e.g., *"If **Lido** stumbles, **10 connected protocols** take collateral impact—starting with **Aave (85%)** and **Morpho (80%)**."*
  - Airier interactive SVG graph (retaining opaque `#0c1018` node backing + border-clipped arrows; clicking any node still traces its real blast radius live from `data.contagion.edges`).
  - Clean top-4 exposed protocols list with human dependency labels (`Staked ETH Collateral`, `Shared Price Oracle`, `Stablecoin Reserve`, `Bridge Custody`).
- **Right Panel — Market Crash & Unlock Simulator:**
  - Token selector (`Aave`, `Hyperliquid`, `Pendle`) + **`Monthly Token Unlocks`** slider (`$1M`–`$50M`) + 4 human regime pills (`Normal Market`, `Heavy Unlocks`, `Market Drop -30%`, `Severe Crash -50%`).
  - **Prominent Stress Gauge** with human verdict pill (`Normal` / `Under Pressure` / `Liquidity Cliff`) and plain-English slippage sentence: e.g., *"Selling $250K in this crash moves price by **8.19%** — orderbooks run thin past the liquidity cliff"* (`819 bps` as quiet secondary mono).
  - 3 clean human metric bars (`90-Day Fees vs. Unlocks`, `Remaining TVL`, `Available Orderbook Depth`).
  - **`ExpandableProof`: `"Under the Hood: Exact Decimal Stress Formula & DuckDB Graph"`** (collapsed by default): Shows `CalcReceipt` ID, exact multiplier table, and `DuckDB Recursive CTE (~5ms · 65 edges)`.

#### Section 6 — 24/7 Smart Alerts & Honest Track Record (`WatchdogRatchetSection.tsx` · `@frontend-labs`, `#watchdog`)
- **Header:** Eyebrow `SMART ALERTS & HONEST TRACK RECORD` · Headline *"Alerts that never spam you at 3 AM—and an AI that *grades its own homework*."* · Subtitle *"Crux mutes routine Bitcoin swings so only real protocol risks wake you up, and locks every forecast so bad calls can't vanish."*
- **Left Panel — Interactive `"3 AM Noise Test"`:**
  - Interactive Scenario Switch (`role="switch"`, `aria-label="Toggle Smart Noise Filter"`): **`Bitcoin drops 4.2% overnight`** — toggle **`Smart Noise Filter: ON`** vs **`Standard Alert App (OFF)`**.
  - Plain-English status line: `3 false alarms muted · Only 2 real protocol risks alert you` vs `Standard app wakes you up 5 times (3 false alarms)`.
  - 5 clean, concise alert rows with human tags (`Muted · Market Noise`, `Muted · Exchange Transfer`, `Muted · Minor Move`, `Alert Sent · Real Liquidity Drop`, `Urgent · Contract Admin Change`).
  - Compact footer callout: **Automatic Trap Filter** — screens high-score setups (`0–100`) for hidden admin keys, active mint switches, or thin books before locking them forward-only.
- **Right Panel — `"Honest Accuracy Scoreboard"`:**
  - Toggle (`layoutId="ratchet-state-pill"`): **`Early Test (Upgrade Blocked)`** vs **`Proven Edge (Ready for Human Approval)`**.
  - 3 clear human accuracy cards:
    - **Independent Calls Verified** (`18 / 40 required` vs `48 / 40`)
    - **Edge Over Market Odds** (`+3.1%` vs `+12.4%` vs Polymarket/Kalshi baseline)
    - **Calibration Accuracy** (`92.6%` vs `96.8%` — *"When Crux says 70%, it happens ~70% of the time"*)
  - Plain-English governance callout: *"Crux never silently rewrites itself. Even after passing every statistical check, a human must review and approve any upgrade."*
  - **`ExpandableProof`: `"Statistical Gate Details (Murphy Brier · BSS · ECE · Kish N_eff · DSR)"`** (collapsed by default): Reveals exact Murphy (1973) `Brier = Reliability − Resolution + Uncertainty` identity, `Kish N_eff >= 40`, `BSS > +0.08`, `ECE < 0.05`, `DSR >= 0.95`, and Gate V5.2 factor-beta audit.

#### Section 7 — Built Like a Vault (`SecurityBoundary.tsx` · `@frontend-core`, `#security`)
- **Header:** Eyebrow `BUILT LIKE A VAULT` · Headline *"Your keys *never touch* the AI. Ever."* · Subtitle *"Crux runs privately on your own machine with strictly read-only blockchain checks—so an AI mistake or poisoned post can never move funds or leak secrets."*
- **3 Airy Human Safety Promise Cards** (horizontal 3-col desktop, stacked mobile, generous padding, zero jargon):
  1. **Runs Privately on Your Machine** — Local-first software. Your watchlists, notes, and API keys stay on your computer.
  2. **Zero Keys or Secrets Inside the AI** — The analysis engine holds zero wallet keys, zero exchange secrets, and zero trading permissions.
  3. **Read-Only & Poison-Proof** — Write transactions are physically blocked, and hidden prompt-injection attacks from web posts are stripped before analysis.
- **`ExpandableProof`: `"Inspect Air-Gapped Sandbox Architecture (Gates V3.1 · V3.3 · V3.5)"`** (collapsed by default):
  - Smoothly expands into the full interactive two-plane architectural schematic (`Sandbox Container` | `NO EGRESS WALL` | `Host Proxy Plane`) + all 6 clickable security layers (`--network=internal`, `ST_RDONLY/EROFS`, `24 stripped env vars`, `SSRF & x402 caps`, `Q1 Quarantine`, `mcp-lock.json`).

#### Section 8 — 50 Live-Monitored Tokens & Welcoming Closing CTA (`VaultUniverseExplorer.tsx` · `@frontend-labs` + `FooterCta.tsx` · `@frontend-core`)
- **`VaultUniverseExplorer.tsx` (`#vault`):**
  - Header: Eyebrow `50 LIVE PROTOCOLS` · Headline *"50 major protocols, *continuously fact-checked*."* · Subtitle *"Explore Ethereum, Solana, Arbitrum, Base, Optimism, and Hyperliquid tokens monitored in your local vault."*
  - Clean chain filter pills + category dropdown + friendly search (`"Search Aave, Solana, lending..."`).
  - **Decluttered Scannable Token Cards:** Token Name + Chain badge + Category pill + 2 clear human figures (`30d Fees` / `Net TVL` or `Price`) + subtle green `59 verified checks` line (remove raw truncated `0x7Fc6...` and `Major EVM` tier noise from the collapsed card face!).
  - **Friendly Forensic Drawer:** Shows human metric tiles (`Real TVL`, `30d Fees`, `Token Price`, `$250K Exit Slippage` formatted as `1.17%` with quiet `117 bps`, `Admin Control`), luminous **`Inspect in App →`** (`/app`) CTA, and a quiet monospace footer row containing the copyable contract address + latest `[E-...]` pin.
- **`FooterCta.tsx` (`#quickstart`):**
  - **Airy Editorial Closing Stage (`.stage-surface` + subtle `.spotlight-emerald`):**
    - Headline: *"Stop guessing. *Verify before you act*."*
    - Subheadline: *"Open your local Crux workspace to inspect live token reports, run Bull vs. Bear trials, simulate crashes, and track every forecast honestly."*
    - Primary CTA: **`Open Crux App →`** (`/app`) + Secondary **`Browse 50 Tokens`** (`#vault`).
  - **`ExpandableProof`: `"For Developers: CLI Quickstart & Self-Hosting"`** (collapsed by default!):
    - Expands into the 5 clean copyable terminal tabs (`Audit`, `Blind Court`, `24/7 Watchdog`, `Air-Gapped Docker`, `Cockpit`).
  - Minimal footer with clear non-advisory disclosure (*Crux delivers impersonal, receipt-backed crypto research—never financial advice or trade-sizing directives*).

### 7.4 Parallel Execution Coordination (`@frontend-core` <-> `@frontend-labs`)
1. `@frontend-core` immediately updates `landing/src/styles/index.css` (adding `.stage-surface`, `.spotlight-emerald`, `.spotlight-cyan` depth utilities) and exports `ExpandableProof` from `landing/src/motion/primitives.tsx`, then pings `@frontend-labs` on the board as soon as those two shared helpers are ready while proceeding with `Navbar`, `HeroSection`, `PipelineExplorer`, `SecurityBoundary`, and `FooterCta`.
2. `@frontend-labs` simultaneously refactors `BlindCourtLab`, `ContagionStressLab`, `WatchdogRatchetSection`, and `VaultUniverseExplorer` to match §7.1–§7.3 (using `ExpandableProof` and `.stage-surface` once ready, or matching the exact spec props) and pings `@frontend-core` with `[done]` once `npx tsc --noEmit` exits 0.
3. `@frontend-core` runs fresh `npm run build` into `src/crux/dashboard/static/landing/` and hands off to `@verifier`.

### 7.5 Round 2 QA & Visual Polish Gate (`@verifier`)
In addition to §6 checks, verify:
- [ ] **5-Second Plain-English Test:** Hero, Navbar, Steps, Bull vs. Bear, Crash Simulator, Smart Alerts, Security, Vault, and Closing CTA are immediately readable by a non-engineer—no front-surface Python filenames, raw model IDs, or unexplained gate codes.
- [ ] **Progressive Disclosure Works Live:** Clicking every `"Verified On-Chain"` / `"Under the Hood"` / `"Inspect Technical Contract"` / `"Statistical Gate Details"` / `"Inspect Air-Gapped Sandbox Architecture"` / `"For Developers: CLI"` button (`aria-expanded`) cleanly reveals authentic cryptographic/engineering proofs and collapses back cleanly.
- [ ] **Visual Depth Elevation:** Focal stages show restrained obsidian glass depth, hairline specular top catchlights, subtle emerald/cyan stage lighting, zero flat box-in-box-in-box clutter, and zero purple AI gradients.
- [ ] **1-Click Crash Scenarios & Hero Normal AI vs. Crux Toggle:** Verified live on Desktop (`1440x900`) and Mobile (`390x844`) with zero console errors, zero HTTP `>= 400`, zero horizontal overflow, and full `prefers-reduced-motion` compliance.

