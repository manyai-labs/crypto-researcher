import { useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import {
  AlertTriangle,
  Award,
  CheckCircle2,
  Database,
  Lock,
  ScanSearch,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  XCircle,
} from 'lucide-react';
import type { ShowcasePayload } from '../data/showcaseData';
import {
  ExpandableProof,
  Reveal,
  SectionHeader,
  StaggerGroup,
  StaggerItem,
} from '../motion/primitives';
import {
  TRANSITION_ENTER,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';

type BlockerMode = 'fake' | 'verified';

interface TechStage {
  id: string;
  index: string;
  title: string;
  gateTag: string;
  sourcePath: string;
  summary: string;
  invariants: string[];
}

export function PipelineExplorer({ data }: { data: ShowcasePayload }) {
  const reduced = useReducedMotion();
  const [blockerMode, setBlockerMode] = useState<BlockerMode>('fake');
  const [activeStageId, setActiveStageId] = useState<string>('gate-d2');

  const {
    protocol_count,
    chain_count,
    verified_receipt_count,
    stripped_secret_count,
    oracle_template_count,
  } = data.telemetry;

  const simpleSteps = [
    {
      num: '01',
      title: 'Check Live Blockchains First',
      description: `Pulls real fees, contract admin controls, and live orderbook depth across ${protocol_count} protocols before any AI writes a word.`,
      icon: ScanSearch,
      tone: 'text-sky-400',
    },
    {
      num: '02',
      title: 'Block Every AI Hallucination',
      description:
        'Automatically checks every dollar figure, percentage, and risk claim against saved proof. Anything unverified is blocked on the spot.',
      icon: ShieldCheck,
      tone: 'text-emerald-400',
    },
    {
      num: '03',
      title: 'Grade Every Forecast Publicly',
      description:
        'Timestamps predictions in a tamper-proof record so you can see real accuracy—no deleting misses or hiding bad calls.',
      icon: Award,
      tone: 'text-amber-400',
    },
  ];

  const techStages: TechStage[] = [
    {
      id: 'registry',
      index: '01',
      title: 'Canonical Protocol Registry',
      gateTag: 'Gate V1.2',
      sourcePath: 'crux-vault/registry.yaml',
      summary: `${protocol_count} protocols across ${chain_count} chains bound to exact EIP-55 checksum addresses or Solana Base58 mints and explicit decimals (6/8/9/18)—zero ticker collisions.`,
      invariants: [
        'Canonical (chain_id, address) uniqueness enforced before audits run',
        'Verified against live on-chain decimals',
      ],
    },
    {
      id: 'sandbox',
      index: '02',
      title: 'Air-Gapped Sandbox',
      gateTag: 'Gates V3.1 · V3.3',
      sourcePath: 'docker/docker-compose.yml',
      summary: `Deterministic verifiers execute inside a --network=internal container with kernel ST_RDONLY /vault:ro mounts and ${stripped_secret_count} stripped secret environment variables.`,
      invariants: [
        'Zero direct internet egress; all reads funnel through Read-Only Data Proxy (:8787)',
        'cap_drop: ALL + no-new-privileges: true',
      ],
    },
    {
      id: 'verifiers',
      index: '03',
      title: 'Deterministic Python Verifiers',
      gateTag: 'Exact Decimal',
      sourcePath: 'src/crux/verifiers/*',
      summary: `5 pure-Python verifiers emit immutable SHA-256 EvidenceReceipts (${verified_receipt_count} verified) pinned to explicit block heights/slots before any LLM receives context.`,
      invariants: [
        'EVM proxy/diamond, Solana Token-2022/BPF v3, deduplicated TVL, exit liquidity & Snapshot Nakamoto',
        'Immutable script_sha256 + raw_payload_sha256',
      ],
    },
    {
      id: 'gate-d2',
      index: '04',
      title: 'Universal Gate D2 Linter',
      gateTag: 'Gates V1.1 · V1.3',
      sourcePath: 'src/crux/gates/citation_linter.py',
      summary:
        'Non-LLM fail-closed regex + Decimal parser gating both FastPath watchdog patches and DeepPath dossiers. Enforces ±0.5% numeric parity, TTL freshness, and mandatory [UNVERIFIED] tagging.',
      invariants: [
        'Rejects METRIC_DRIFT (>0.5%), UNCITED_METRIC, STALE_RECEIPT, and MISSING_UNVERIFIED_TAG',
        'Zero LLM discretion—blocks writes automatically when violations > 0',
      ],
    },
    {
      id: 'ledger',
      index: '05',
      title: 'SHA-256 Hash-Chained Ledger',
      gateTag: 'Gates V4.2 · V5.1',
      sourcePath: 'src/crux/ledger/store.py',
      summary: `Append-only prev_hash -> entry_hash chain from GENESIS_HASH resolving unconditionally against ${oracle_template_count} pinned JSON oracle templates (incl. Kalshi & Polymarket).`,
      invariants: [
        `Ledger integrity valid=${String(data.telemetry.ledger_chain_valid)}`,
        'Risk-watch triggers never exempt Brier / Murphy scoring',
      ],
    },
  ];

  const activeStage = techStages.find((s) => s.id === activeStageId) ?? techStages[3];

  return (
    <section id="pipeline" className="section-divider relative py-24 lg:py-32">
      <div className="mx-auto max-w-7xl px-5 sm:px-6 lg:px-8">
        <SectionHeader
          eyebrow="How It Works"
          title="Three safeguards between raw data and"
          accent="your decisions."
          description="Crux pulls live blockchain numbers first so AI can analyze—never invent."
        />

        {/* Part A — Airy 3-Step Guided Flow (Zero Jargon, Generous Whitespace) */}
        <StaggerGroup className="mt-12 grid grid-cols-1 gap-6 md:grid-cols-3">
          {simpleSteps.map((step) => {
            const Icon = step.icon;
            return (
              <StaggerItem key={step.num} y={TRAVEL.sm}>
                <div className="flex h-full flex-col rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6 lg:p-7">
                  <div className="flex items-center justify-between">
                    <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-white/[0.09] bg-[#0c1018]">
                      <Icon className={`h-5 w-5 ${step.tone}`} aria-hidden="true" />
                    </span>
                    <span className="font-mono text-[12px] font-medium tabular-nums text-[#8490a6]">
                      {step.num}
                    </span>
                  </div>
                  <h3 className="mt-5 text-[18px] font-semibold tracking-[-0.015em] text-[#eef1f6]">
                    {step.title}
                  </h3>
                  <p className="mt-2.5 text-[14.5px] leading-[1.6] text-[#b6c0d2]">
                    {step.description}
                  </p>
                </div>
              </StaggerItem>
            );
          })}
        </StaggerGroup>

        {/* Part B — Interactive "Try Breaking It: Hallucination Blocker" Stage */}
        <Reveal delay={0.06} y={TRAVEL.md} className="mt-12">
          <div className="mb-3 flex items-center gap-2 text-[12.5px] text-[#9aa6bd]">
            <span className="h-1.5 w-1.5 rounded-full bg-rose-400" aria-hidden="true" />
            <span>Test what happens when an AI tries to exaggerate numbers</span>
          </div>

          <div className="stage-surface overflow-hidden rounded-2xl">
            <div className="flex flex-wrap items-center justify-between gap-4 border-b border-white/[0.08] px-5 py-4 sm:px-7">
              <div>
                <div className="text-[16px] font-semibold text-[#eef1f6]">
                  Try Breaking It: Hallucination Blocker
                </div>
                <p className="mt-0.5 text-[13px] text-[#8490a6]">
                  Switch modes to see how Crux checks every number against live proof before anything publishes.
                </p>
              </div>

              {/* Clean 2-Way Toggle */}
              <div
                role="tablist"
                aria-label="Test Hallucination Blocker"
                className="grid w-full grid-cols-2 gap-1.5 rounded-xl border border-white/[0.08] bg-[#06080d]/90 p-1 sm:w-auto"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={blockerMode === 'fake'}
                  onClick={() => setBlockerMode('fake')}
                  className={[
                    'relative flex items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-[12.5px] font-semibold transition-colors duration-200',
                    blockerMode === 'fake'
                      ? 'text-rose-200'
                      : 'text-[#8490a6] hover:text-[#b6c0d2]',
                  ].join(' ')}
                >
                  {blockerMode === 'fake' ? (
                    <motion.span
                      layoutId="gate-d2-toggle"
                      transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                      className="absolute inset-0 rounded-lg border border-rose-500/35 bg-rose-500/14"
                    />
                  ) : null}
                  <ShieldAlert className="relative z-10 h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="relative z-10">Test Fake AI Claim</span>
                </button>

                <button
                  type="button"
                  role="tab"
                  aria-selected={blockerMode === 'verified'}
                  onClick={() => setBlockerMode('verified')}
                  className={[
                    'relative flex items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-[12.5px] font-semibold transition-colors duration-200',
                    blockerMode === 'verified'
                      ? 'text-emerald-200'
                      : 'text-[#8490a6] hover:text-[#b6c0d2]',
                  ].join(' ')}
                >
                  {blockerMode === 'verified' ? (
                    <motion.span
                      layoutId="gate-d2-toggle"
                      transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                      className="absolute inset-0 rounded-lg border border-emerald-500/35 bg-emerald-500/14"
                    />
                  ) : null}
                  <CheckCircle2 className="relative z-10 h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="relative z-10">Test Verified Claim</span>
                </button>
              </div>
            </div>

            <div className="p-5 sm:p-7">
              <motion.div
                key={blockerMode}
                initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                animate={{ opacity: 1, y: 0 }}
                transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
              >
                {blockerMode === 'fake' ? (
                  <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-center">
                    <div className="lg:col-span-7">
                      <div className="text-[11.5px] font-semibold uppercase tracking-[0.1em] text-rose-300">
                        Draft AI Statement (Intercepted)
                      </div>
                      <p className="mt-3 rounded-xl border border-rose-500/25 bg-rose-500/[0.05] p-5 text-[16px] leading-[1.65] text-[#eef1f6]">
                        &ldquo;Aave collected{' '}
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-mono text-[14.5px] text-rose-200 line-through">
                          $95.0M
                        </span>{' '}
                        in 30-day fees, and selling $250K moves the price by only{' '}
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-mono text-[14.5px] text-rose-200">
                          0.45%
                        </span>
                        .&rdquo;
                      </p>
                    </div>

                    <div className="lg:col-span-5">
                      <div className="rounded-xl border border-rose-500/30 bg-[#070a11] p-5">
                        <div className="inline-flex items-center gap-2 text-[14px] font-semibold text-rose-300">
                          <XCircle className="h-4.5 w-4.5" aria-hidden="true" />
                          <span>Blocked before publishing</span>
                        </div>
                        <p className="mt-2 text-[13.5px] leading-[1.55] text-[#b6c0d2]">
                          AI claimed $95M fees (+13% too high) and invented a 0.45% slippage
                          number with zero source.
                        </p>
                        <div className="mt-3.5 space-y-1.5 font-mono text-[11.5px]">
                          <div className="flex items-center justify-between text-rose-300">
                            <span>Live proof says:</span>
                            <span>$84.11M fees · 1.17% impact</span>
                          </div>
                          <div className="flex items-center justify-between text-[#8490a6]">
                            <span>Allowed tolerance:</span>
                            <span>±0.5% max</span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-center">
                    <div className="lg:col-span-7">
                      <div className="text-[11.5px] font-semibold uppercase tracking-[0.1em] text-emerald-300">
                        Fact-Checked Report (Cleared)
                      </div>
                      <p className="mt-3 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.05] p-5 text-[16px] leading-[1.65] text-[#eef1f6]">
                        &ldquo;Aave generated{' '}
                        <span className="rounded bg-emerald-500/18 px-1.5 py-0.5 font-mono text-[14.5px] text-emerald-200">
                          $84.11M
                        </span>{' '}
                        in 30-day fees (
                        <span className="rounded bg-emerald-500/18 px-1.5 py-0.5 font-mono text-[14.5px] text-emerald-200">
                          22.5%
                        </span>{' '}
                        protocol revenue), while a $250K sell moves price by{' '}
                        <span className="rounded bg-emerald-500/18 px-1.5 py-0.5 font-mono text-[14.5px] text-emerald-200">
                          1.17%
                        </span>
                        .&rdquo;
                      </p>
                    </div>

                    <div className="lg:col-span-5">
                      <div className="rounded-xl border border-emerald-500/30 bg-[#070a11] p-5">
                        <div className="inline-flex items-center gap-2 text-[14px] font-semibold text-emerald-300">
                          <CheckCircle2 className="h-4.5 w-4.5" aria-hidden="true" />
                          <span>Approved to publish</span>
                        </div>
                        <p className="mt-2 text-[13.5px] leading-[1.55] text-[#b6c0d2]">
                          Every figure matches live blockchain proof within 0.5% tolerance
                          and links to an immutable receipt.
                        </p>
                        <div className="mt-3.5 flex flex-wrap gap-2 font-mono text-[11px]">
                          <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
                            [E-d517ac993ce8] OK
                          </span>
                          <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
                            [E-031b87c7ae68] OK
                          </span>
                        </div>
                      </div>
                    </div>
                  </div>
                )}
              </motion.div>
            </div>
          </div>
        </Reveal>

        {/* Part C — Progressive Disclosure: Full 5-Stage Engineering Pipeline & Gate D2 Linter */}
        <div className="mt-6">
          <ExpandableProof
            label="Under the Hood: 5-Stage Forensic Pipeline & Gate D2 Rules"
            badge="For Engineers · Non-LLM Citation Linter"
          >
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* 5-Stage Selector */}
              <div
                role="tablist"
                aria-label="5-Stage Technical Pipeline"
                className="flex flex-col gap-2 lg:col-span-5"
              >
                {techStages.map((stage) => {
                  const isSelected = stage.id === activeStage.id;
                  return (
                    <button
                      key={stage.id}
                      type="button"
                      role="tab"
                      aria-selected={isSelected}
                      onClick={() => setActiveStageId(stage.id)}
                      className={[
                        'relative flex items-center justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-left transition-colors duration-200',
                        isSelected
                          ? 'border-emerald-400/35 bg-[#111622] text-[#eef1f6]'
                          : 'border-white/[0.07] bg-[#070a11] text-[#8490a6] hover:border-white/[0.15] hover:text-[#b6c0d2]',
                      ].join(' ')}
                    >
                      <span className="flex items-center gap-2.5">
                        <span className="font-mono text-[11px] font-semibold text-emerald-300">
                          {stage.index}
                        </span>
                        <span className="text-[13px] font-medium text-[#eef1f6]">
                          {stage.title}
                        </span>
                      </span>
                      <span className="font-mono text-[10px] text-[#8490a6]">
                        {stage.gateTag}
                      </span>
                    </button>
                  );
                })}
              </div>

              {/* Active Stage Technical Detail + Linter Codes */}
              <div className="lg:col-span-7">
                <motion.div
                  key={activeStage.id}
                  initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                  className="rounded-xl border border-white/[0.08] bg-[#070a11] p-4 sm:p-5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.1em] text-emerald-300">
                      <Database className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>
                        Stage {activeStage.index} · {activeStage.gateTag}
                      </span>
                    </span>
                    <code className="rounded border border-white/[0.08] bg-[#0c1018] px-2 py-0.5 font-mono text-[11px] text-[#b6c0d2]">
                      {activeStage.sourcePath}
                    </code>
                  </div>

                  <p className="mt-3 text-[13.5px] leading-[1.6] text-[#b6c0d2]">
                    {activeStage.summary}
                  </p>

                  <ul className="mt-3.5 space-y-1.5">
                    {activeStage.invariants.map((inv) => (
                      <li
                        key={inv}
                        className="flex items-start gap-2 font-mono text-[11.5px] text-[#eef1f6]"
                      >
                        <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" aria-hidden="true" />
                        <span>{inv}</span>
                      </li>
                    ))}
                  </ul>

                  <div className="mt-4 rounded-lg border border-white/[0.07] bg-[#05070c] p-3 font-mono text-[11px] text-[#b6c0d2]">
                    <div className="flex items-center gap-2 text-amber-300">
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                      <span>Gate D2 Fail-Closed Rejection Codes:</span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1.5 text-[10.5px]">
                      <span className="rounded border border-rose-500/25 bg-rose-500/10 px-1.5 py-0.5 text-rose-300">
                        METRIC_DRIFT (&gt;0.5%)
                      </span>
                      <span className="rounded border border-rose-500/25 bg-rose-500/10 px-1.5 py-0.5 text-rose-300">
                        UNCITED_METRIC
                      </span>
                      <span className="rounded border border-amber-500/25 bg-amber-500/10 px-1.5 py-0.5 text-amber-300">
                        MISSING_UNVERIFIED_TAG
                      </span>
                      <span className="rounded border border-white/[0.10] bg-white/[0.03] px-1.5 py-0.5 text-[#b6c0d2]">
                        STALE_RECEIPT
                      </span>
                    </div>
                    <div className="mt-2 inline-flex items-center gap-1.5 text-emerald-300/90">
                      <Terminal className="h-3 w-3" aria-hidden="true" />
                      <span>lint_markdown_output() · exact Decimal parity · zero LLM discretion</span>
                    </div>
                  </div>
                </motion.div>
              </div>
            </div>
          </ExpandableProof>
        </div>
      </div>
    </section>
  );
}
