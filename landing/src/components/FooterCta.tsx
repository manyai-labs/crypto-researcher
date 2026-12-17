import { useEffect, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import { ArrowRight, Check, Copy, Terminal } from 'lucide-react';
import type { ShowcasePayload } from '../data/showcaseData';
import { ExpandableProof, Reveal } from '../motion/primitives';
import { TRANSITION_MICRO, TRAVEL } from '../motion/tokens';

interface CliTab {
  id: string;
  label: string;
  caption: string;
  commands: Array<{ comment?: string; cmd: string }>;
}

const CLI_TABS: CliTab[] = [
  {
    id: 'audit',
    label: 'Audit',
    caption: 'Sync environment, list all 50 canonical protocols, and run verified audits.',
    commands: [
      { comment: '# Sync Python 3.12+ workspace', cmd: 'uv sync --extra dev' },
      { comment: '# List 50 canonical protocols across 6 chains', cmd: 'uv run crux list' },
      { comment: '# Run deterministic forensic audits (Gate D2 enforced)', cmd: 'uv run crux audit aave' },
      { cmd: 'uv run crux audit pyusd-solana' },
      { comment: '# Verify receipt parity across the entire vault', cmd: 'uv run crux verify-vault' },
    ],
  },
  {
    id: 'court',
    label: 'Blind Court',
    caption: 'Convene isolated Bull/Bear benches + independent judge and verify ledger hash chain.',
    commands: [
      { comment: '# Blind Blue/Red -> Gate D1 -> Quant -> Cross-Model Judge', cmd: 'uv run crux court aave' },
      { comment: '# Verify SHA-256 hash-chained forecast ledger', cmd: 'uv run crux verify-ledger' },
      { comment: '# Inspect calibration accuracy scoreboard', cmd: 'uv run crux score' },
      { comment: '# Preview resolution across all 6 pinned oracle templates', cmd: 'uv run crux resolve --dry-run' },
    ],
  },
  {
    id: 'watchdog',
    label: '24/7 Watchdog',
    caption: 'Run smart noise-filtered alerts, contagion blast radius, and crash stress simulator.',
    commands: [
      { comment: '# Single-pass Tier-0 materiality watchdog + verified wiki patch', cmd: 'uv run crux watch --once' },
      { comment: '# Sub-10ms DuckDB recursive blast-radius ranking', cmd: 'uv run crux contagion --top' },
      { comment: '# 4-Regime crash & token unlock stress simulator', cmd: 'uv run crux simulate aave --monthly-unlock-usd 5000000' },
      { comment: '# Inspect Shadow Ratchet promotion gates', cmd: 'uv run crux ratchet-status' },
    ],
  },
  {
    id: 'docker',
    label: 'Air-Gapped Docker',
    caption: 'Verify container isolation invariants and run audits inside --network=internal.',
    commands: [
      { comment: '# Start Read-Only Data Proxy in dedicated Compose project', cmd: 'docker compose -p crux-selftest -f docker/docker-compose.yml up -d data-proxy' },
      { comment: '# Verify zero secrets, read-only mounts, blocked egress & SSRF', cmd: 'docker compose -p crux-selftest -f docker/docker-compose.yml --profile run run --rm sandbox --self-test' },
      { comment: '# Run live deterministic protocol audit inside air-gapped sandbox', cmd: 'docker compose -p crux-selftest -f docker/docker-compose.yml --profile run run --rm sandbox --audit aave' },
    ],
  },
  {
    id: 'cockpit',
    label: 'App Server',
    caption: 'Launch your local Crux web app with live vault telemetry.',
    commands: [
      { comment: '# Start local FastAPI server (/ overview + /app workspace)', cmd: 'uv run crux dashboard --host 127.0.0.1 --port 8080' },
      { comment: '# Pin external MCP server schemas fail-closed', cmd: 'uv run crux mcp-lock' },
    ],
  },
];

export function FooterCta({ data }: { data: ShowcasePayload }) {
  const reduced = useReducedMotion();
  const [activeTabId, setActiveTabId] = useState<string>('audit');
  const [copiedTabId, setCopiedTabId] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const activeTab = CLI_TABS.find((t) => t.id === activeTabId) ?? CLI_TABS[0];
  const isCopied = copiedTabId === activeTab.id;

  const handleCopy = async () => {
    const rawText = activeTab.commands.map((c) => c.cmd).join('\n');
    const tabId = activeTab.id;
    try {
      await navigator.clipboard.writeText(rawText);
      setCopiedTabId(tabId);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopiedTabId((curr) => (curr === tabId ? null : curr));
      }, 1600);
    } catch {
      // Clipboard may be unavailable in restricted contexts
    }
  };

  const { protocol_count, verified_receipt_count } = data.telemetry;

  return (
    <footer id="quickstart" className="section-divider relative pt-24 pb-14 lg:pt-32">
      <div className="mx-auto max-w-7xl px-5 sm:px-6 lg:px-8">
        {/* Part 1 — Serene Editorial Closing Stage */}
        <Reveal y={TRAVEL.md}>
          <div className="stage-surface relative overflow-hidden rounded-3xl px-6 py-14 text-center sm:px-12 sm:py-16">
            <div
              aria-hidden="true"
              className="pointer-events-none absolute inset-x-0 top-0 h-56 spotlight-emerald"
            />

            <div className="relative mx-auto max-w-2xl">
              <div className="inline-flex items-center gap-2 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-3.5 py-1 font-mono text-[11px] font-medium tabular-nums text-emerald-300">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
                <span>
                  {protocol_count} Live Protocols · {verified_receipt_count} Verified Checks · 100% Local
                </span>
              </div>

              <h2 className="mt-6 text-[clamp(2rem,3.8vw,3.25rem)] font-semibold leading-[1.08] tracking-[-0.03em] text-[#eef1f6]">
                Stop guessing.{' '}
                <span className="font-editorial text-[1.12em] font-normal">
                  Verify before you act.
                </span>
              </h2>

              <p className="mx-auto mt-4 max-w-[54ch] text-[16px] leading-[1.6] text-[#b6c0d2]">
                Open your local Crux workspace to inspect live token reports, run Bull vs.
                Bear trials, simulate crashes, and track every forecast honestly.
              </p>

              <div className="mt-8 flex flex-wrap items-center justify-center gap-3.5">
                <a
                  href="/app"
                  className="btn-primary-luminous inline-flex h-12 items-center gap-2 rounded-lg px-6 text-[14.5px]"
                >
                  <span>Open Crux App</span>
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </a>
                <a
                  href="#vault"
                  className="inline-flex h-12 items-center gap-2 rounded-lg border border-white/[0.14] bg-white/[0.03] px-5 text-[14.5px] font-medium text-[#eef1f6] transition-colors duration-200 hover:border-white/[0.24] hover:bg-white/[0.06]"
                >
                  <span>Browse 50 Tokens</span>
                </a>
              </div>
            </div>
          </div>
        </Reveal>

        {/* Part 2 — Progressive Disclosure: Collapsible Developer CLI & Self-Hosting */}
        <div className="mt-8">
          <ExpandableProof
            label="For Developers: CLI Quickstart & Self-Hosting"
            badge="Python 3.12+ · uv · Docker"
          >
            <div className="overflow-hidden rounded-xl border border-white/[0.09] bg-[#06080d]">
              {/* CLI Tab Bar */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] bg-[#0a0d14] px-3 py-2.5 sm:px-4">
                <div
                  role="tablist"
                  aria-label="CLI Quickstart Workflows"
                  className="flex flex-wrap items-center gap-1"
                >
                  {CLI_TABS.map((tab) => {
                    const isSelected = tab.id === activeTab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={isSelected}
                        onClick={() => setActiveTabId(tab.id)}
                        className={[
                          'relative rounded-md px-2.5 py-1.5 font-mono text-[11.5px] font-medium transition-colors duration-200',
                          isSelected
                            ? 'text-[#eef1f6]'
                            : 'text-[#8490a6] hover:text-[#b6c0d2]',
                        ].join(' ')}
                      >
                        {isSelected ? (
                          <motion.span
                            layoutId="cli-tab"
                            transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                            className="absolute inset-0 rounded-md border border-white/[0.14] bg-[#141a27]"
                          />
                        ) : null}
                        <span className="relative z-10">{tab.label}</span>
                      </button>
                    );
                  })}
                </div>

                <button
                  type="button"
                  onClick={handleCopy}
                  className="inline-flex h-7 items-center gap-1.5 rounded-md border border-white/[0.10] bg-[#111622] px-2.5 font-mono text-[11px] text-[#b6c0d2] transition-colors duration-200 hover:border-white/[0.20] hover:text-[#eef1f6]"
                >
                  {isCopied ? (
                    <>
                      <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                      <span className="text-emerald-300">Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>Copy</span>
                    </>
                  )}
                </button>
              </div>

              {/* Terminal Body */}
              <div className="p-4 sm:p-5">
                <motion.div
                  key={activeTab.id}
                  initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                >
                  <p className="mb-3.5 flex items-center gap-2 font-mono text-[11.5px] text-[#8490a6]">
                    <Terminal className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                    <span>{activeTab.caption}</span>
                  </p>

                  <div className="crux-scroll overflow-x-auto rounded-lg border border-white/[0.07] bg-[#04060a] p-4 font-mono text-[12px] leading-[1.75]">
                    {activeTab.commands.map((entry, idx) => (
                      <div
                        key={`${activeTab.id}-${idx}`}
                        className={idx > 0 && entry.comment ? 'mt-2' : ''}
                      >
                        {entry.comment ? (
                          <div className="text-[#8490a6]">{entry.comment}</div>
                        ) : null}
                        <div className="flex items-start gap-2 text-[#eef1f6]">
                          <span className="select-none text-emerald-400/80">$</span>
                          <code className="whitespace-pre">{entry.cmd}</code>
                        </div>
                      </div>
                    ))}
                  </div>
                </motion.div>
              </div>
            </div>
          </ExpandableProof>
        </div>

        {/* Part 3 — Minimal Grounded Non-Advisory Footer */}
        <div className="mt-12 flex flex-col items-start justify-between gap-4 border-t border-white/[0.07] pt-8 text-[13px] text-[#8490a6] md:flex-row md:items-center">
          <div className="max-w-2xl leading-[1.6]">
            <span className="font-semibold text-[#eef1f6]">CRUX v2</span> — Impersonal,
            receipt-backed crypto research—never financial advice or trade-sizing
            directives.
          </div>

          <div className="flex flex-wrap items-center gap-5 text-[13px]">
            <a
              href="/app"
              className="font-medium text-[#eef1f6] transition-colors duration-200 hover:text-emerald-300"
            >
              Open App
            </a>
            <a href="#pipeline" className="transition-colors duration-200 hover:text-[#eef1f6]">
              How It Works
            </a>
            <a href="#court" className="transition-colors duration-200 hover:text-[#eef1f6]">
              Bull vs. Bear
            </a>
            <a href="#risk" className="transition-colors duration-200 hover:text-[#eef1f6]">
              Crash Simulator
            </a>
            <a href="#watchdog" className="transition-colors duration-200 hover:text-[#eef1f6]">
              Smart Alerts
            </a>
            <a href="#vault" className="transition-colors duration-200 hover:text-[#eef1f6]">
              50 Tokens
            </a>
          </div>
        </div>
      </div>
    </footer>
  );
}
