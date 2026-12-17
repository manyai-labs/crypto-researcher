import { useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import {
  Ban,
  Cpu,
  FileLock2,
  HardDrive,
  KeyRound,
  Laptop,
  Lock,
  Network,
  ShieldCheck,
} from 'lucide-react';
import type { ShowcasePayload } from '../data/showcaseData';
import {
  ExpandableProof,
  SectionHeader,
  StaggerGroup,
  StaggerItem,
} from '../motion/primitives';
import {
  TRANSITION_ENTER,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';

type ZoneKey =
  | 'network-wall'
  | 'ro-mounts'
  | 'zero-secrets'
  | 'data-proxy'
  | 'quarantine'
  | 'mcp-lock';

interface DefenseLayer {
  id: ZoneKey;
  gate: string;
  title: string;
  shortDesc: string;
  plane: 'Sandbox Plane' | 'Isolation Boundary' | 'Host / Proxy Plane';
  tone: 'emerald' | 'sky' | 'amber' | 'rose';
  modulePath: string;
  proofCommand: string;
  proofResult: string;
  invariants: string[];
}

export function SecurityBoundary({ data }: { data: ShowcasePayload }) {
  const reduced = useReducedMotion();
  const [selectedLayer, setSelectedLayer] = useState<ZoneKey>('network-wall');
  const secretCount = data.telemetry.stripped_secret_count;

  const safetyPromises = [
    {
      title: 'Runs Privately on Your Machine',
      description:
        'Local-first software. Your watchlists, research notes, and API keys stay strictly on your own computer.',
      icon: Laptop,
      accent: 'text-emerald-400',
    },
    {
      title: 'Zero Keys or Secrets Inside the AI',
      description:
        'The analysis engine holds zero wallet keys, zero exchange secrets, and zero trading permissions—ever.',
      icon: Lock,
      accent: 'text-sky-400',
    },
    {
      title: 'Read-Only & Injection-Filtered',
      description:
        'Write transactions are blocked at the proxy boundary, and known prompt-injection patterns from web posts are stripped before analysis.',
      icon: ShieldCheck,
      accent: 'text-emerald-400',
    },
  ];

  const layers: DefenseLayer[] = [
    {
      id: 'network-wall',
      gate: 'Gate V3.1',
      title: 'Air-Gapped Network Isolation',
      shortDesc: '--network=internal · direct internet egress physically blocked',
      plane: 'Isolation Boundary',
      tone: 'rose',
      modulePath: 'docker/docker-compose.yml · src/crux/verifiers/runner.py',
      proofCommand:
        'docker compose -p crux-selftest -f docker/docker-compose.yml --profile run run --rm sandbox --self-test',
      proofResult: 'direct_egress_blocked=True · proxy_only_route=http://data-proxy:8787',
      invariants: [
        'Sandbox attaches strictly to internal-only bridge network (internal: true)',
        'Direct outbound DNS & TCP egress probes fail closed during container --self-test',
        'Container runs with cap_drop: ALL and security_opt: no-new-privileges:true',
      ],
    },
    {
      id: 'ro-mounts',
      gate: 'Gate V3.3',
      title: 'Kernel Read-Only Mounts',
      shortDesc: 'ST_RDONLY / EROFS enforced on /vault:ro & /app:ro',
      plane: 'Sandbox Plane',
      tone: 'emerald',
      modulePath: 'src/crux/verifiers/runner.py (_check_readonly_dir)',
      proofCommand: 'statvfs("/vault").f_flag & ST_RDONLY -> EROFS write probe',
      proofResult: 'vault_read_only=True · app_read_only=True · out_writable=True',
      invariants: [
        'Verifies real kernel ST_RDONLY flags & errno.EROFS, never soft permission masks',
        'Immutable canonical registry and receipts cannot be tampered with by running code',
        'Audit outputs write exclusively to ephemeral /out volume',
      ],
    },
    {
      id: 'zero-secrets',
      gate: `${secretCount} Stripped Vars`,
      title: 'Zero-Secret Sandbox Environment',
      shortDesc: '22 API/RPC/LLM/webhook secrets + 2 signer/sidecar flags absent',
      plane: 'Sandbox Plane',
      tone: 'emerald',
      modulePath: 'src/crux/verifiers/runner.py (FORBIDDEN_SECRET_ENV_VARS)',
      proofCommand: 'assert [k for k in FORBIDDEN_SECRET_ENV_VARS if os.getenv(k)] == []',
      proofResult: `checked_count=${secretCount} · leaked_keys=[] · PASSED`,
      invariants: [
        'Venice, Alchemy, Helius, Etherscan, Safe, GitHub, LiteLLM, Telegram & Discord keys live ONLY on host proxy',
        'Even a compromised verifier process inside the container holds zero credentials to exfiltrate',
        'x402 signer enable flag & Tradoor sidecar URL are strictly forbidden inside sandbox',
      ],
    },
    {
      id: 'data-proxy',
      gate: 'Gates V3.1 · V6.1',
      title: 'Read-Only Proxy, SSRF & x402 Spend Guard',
      shortDesc: '403 write-RPC/SSRF blocks + <=$0.25/call, <=$5/day x402 caps',
      plane: 'Host / Proxy Plane',
      tone: 'sky',
      modulePath: 'src/crux/proxy/app.py · src/crux/proxy/x402_guard.py · ssrf.py',
      proofCommand: 'POST /rpc {method:"eth_sendRawTransaction"} -> HTTP 403',
      proofResult: 'write_rpc=403 · metadata_169_254=403 · x402_caps=($0.25/$5/$25)',
      invariants: [
        'Blocks write JSON-RPC methods (eth_sendRawTransaction, sendTransaction) with HTTP 403',
        'Blocks RFC1918 / loopback / 169.254.169.254 cloud metadata SSRF vectors',
        'Proxy-isolated X402SpendGuard caps micropayments at <=$0.25/call, <=$5/day, <=$25 disposable wallet across 4 HTTPS allow-listed vendors',
      ],
    },
    {
      id: 'quarantine',
      gate: 'Gates V3.2 · V3.5',
      title: 'Q1 Prompt-Injection Quarantine',
      shortDesc: 'Strips HTML, bidi Unicode, Morse & imperative overrides',
      plane: 'Host / Proxy Plane',
      tone: 'amber',
      modulePath: 'src/crux/security/quarantine.py · tests/security/',
      proofCommand: 'uv run pytest tests/security/ -v',
      proofResult: 'trust_label="UNTRUSTED_NARRATIVE" · physically severed from verifiers',
      invariants: [
        'Deterministic NFKC normalization + stripping of HTML comments, <script>/<svg>, zero-width & bidi Unicode',
        'Detects & redacts obfuscated Morse blocks and imperative prompt-override phrases',
        'Untrusted narratives (ERC-20 names, Snapshot posts, READMEs) are physically severed from executable verifiers',
      ],
    },
    {
      id: 'mcp-lock',
      gate: 'Supply Chain',
      title: 'Supply-Chain Tool Schema Pinning',
      shortDesc: 'mcp-lock.json fail-closed SHA-256 verification',
      plane: 'Host / Proxy Plane',
      tone: 'sky',
      modulePath: 'mcp-lock.json · src/crux/security/mcp_pin.py',
      proofCommand: 'uv run crux mcp-lock',
      proofResult: 'policy="fail_closed_on_schema_mismatch" · 2 pinned MCP servers',
      invariants: [
        'Pins allowed_tools and SHA-256 tool schemas for delphi-free-mcp and openbb-odp-mcp',
        'Fail-closed refusal if an upstream MCP server mutates tool signatures or injects rogue tools',
        'Separates quarantined_narrative lane from deterministic_macro lane explicitly',
      ],
    },
  ];

  const active = layers.find((l) => l.id === selectedLayer) ?? layers[0];

  const zoneClass = (zone: ZoneKey, accent: 'emerald' | 'sky' | 'amber' | 'rose') => {
    const isHit = selectedLayer === zone;
    const activeMap = {
      emerald: 'border-emerald-400/50 bg-emerald-500/12 text-[#eef1f6]',
      sky: 'border-sky-400/50 bg-sky-500/12 text-[#eef1f6]',
      amber: 'border-amber-400/50 bg-amber-500/12 text-[#eef1f6]',
      rose: 'border-rose-400/55 bg-rose-500/12 text-[#eef1f6]',
    };
    return [
      'w-full rounded-lg border p-3 text-left transition-colors duration-[400ms] ease-[cubic-bezier(0.22,1,0.36,1)]',
      isHit
        ? activeMap[accent]
        : 'border-white/[0.08] bg-[#090d14] text-[#b6c0d2] hover:border-white/[0.16]',
    ].join(' ');
  };

  return (
    <section id="security" className="section-divider relative py-24 lg:py-32">
      <div className="mx-auto max-w-7xl px-5 sm:px-6 lg:px-8">
        <SectionHeader
          eyebrow="Built Like a Vault"
          title="Your keys"
          accent="never touch the AI. Ever."
          description="Crux runs privately on your own machine with strictly read-only blockchain checks—blocking write transactions and isolating credentials outside the analysis sandbox."
        />

        {/* Part A — 3 Airy Human Safety Promise Cards */}
        <StaggerGroup className="mt-12 grid grid-cols-1 gap-6 md:grid-cols-3">
          {safetyPromises.map((promise) => {
            const Icon = promise.icon;
            return (
              <StaggerItem key={promise.title} y={TRAVEL.sm}>
                <div className="flex h-full flex-col rounded-2xl border border-white/[0.08] bg-white/[0.02] p-6 lg:p-7">
                  <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-white/[0.09] bg-[#0c1018]">
                    <Icon className={`h-5 w-5 ${promise.accent}`} aria-hidden="true" />
                  </span>
                  <h3 className="mt-5 text-[18px] font-semibold tracking-[-0.015em] text-[#eef1f6]">
                    {promise.title}
                  </h3>
                  <p className="mt-2.5 text-[14.5px] leading-[1.6] text-[#b6c0d2]">
                    {promise.description}
                  </p>
                </div>
              </StaggerItem>
            );
          })}
        </StaggerGroup>

        {/* Part B — Progressive Disclosure: Full Interactive Air-Gapped Sandbox Architecture */}
        <div className="mt-8">
          <ExpandableProof
            label="Inspect Air-Gapped Sandbox Architecture"
            badge="Gates V3.1 · V3.3 · V3.5"
          >
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Left 7 cols — Interactive Two-Plane Execution Schematic */}
              <div className="lg:col-span-7">
                <div className="grid grid-cols-1 gap-4 md:grid-cols-11 md:items-stretch">
                  {/* Plane A: Sandbox Container */}
                  <div className="flex flex-col justify-between rounded-xl border border-white/[0.09] bg-[#06080d] p-3.5 md:col-span-5">
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-emerald-300">
                          Sandbox Container
                        </span>
                        <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[9.5px] text-emerald-300">
                          crux_internal
                        </span>
                      </div>
                      <p className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                        cap_drop: ALL · read_only: true
                      </p>

                      <div className="mt-3 space-y-2.5">
                        <button
                          type="button"
                          onClick={() => setSelectedLayer('ro-mounts')}
                          className={zoneClass('ro-mounts', 'emerald')}
                        >
                          <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-[#eef1f6]">
                            <HardDrive className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                            <span>/vault:ro &amp; /app:ro</span>
                          </div>
                          <div className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                            Kernel ST_RDONLY / EROFS · ephemeral /out
                          </div>
                        </button>

                        <button
                          type="button"
                          onClick={() => setSelectedLayer('zero-secrets')}
                          className={zoneClass('zero-secrets', 'emerald')}
                        >
                          <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-[#eef1f6]">
                            <KeyRound className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                            <span>Zero-Secret Environment</span>
                          </div>
                          <div className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                            {secretCount} forbidden API/RPC keys absent
                          </div>
                        </button>

                        <div className="rounded-lg border border-white/[0.06] bg-[#0b0f17] p-2.5 font-mono text-[10.5px] text-[#8490a6]">
                          <div className="flex items-center gap-1.5 text-[#b6c0d2]">
                            <Cpu className="h-3 w-3 text-sky-400" aria-hidden="true" />
                            <span>5 Exact-Decimal Python Verifiers</span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Center Barrier: Physical Network Wall */}
                  <div className="flex flex-col items-center justify-center md:col-span-1">
                    <button
                      type="button"
                      onClick={() => setSelectedLayer('network-wall')}
                      aria-label="Inspect Air-Gapped Network Isolation Wall"
                      className={[
                        'flex w-full flex-row items-center justify-center gap-2 rounded-lg border px-2 py-2.5 font-mono text-[10px] font-semibold uppercase tracking-[0.08em] transition-colors duration-[400ms] ease-[cubic-bezier(0.22,1,0.36,1)] md:h-full md:flex-col md:py-4',
                        selectedLayer === 'network-wall'
                          ? 'border-rose-400/55 bg-rose-500/14 text-rose-200'
                          : 'border-rose-500/25 bg-rose-500/[0.06] text-rose-300/90 hover:border-rose-400/45',
                      ].join(' ')}
                    >
                      <Ban className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                      <span className="md:[writing-mode:vertical-rl] md:rotate-180">
                        NO EGRESS · INTERNAL WALL
                      </span>
                    </button>
                  </div>

                  {/* Plane B: Host Proxy Plane */}
                  <div className="flex flex-col justify-between rounded-xl border border-white/[0.09] bg-[#06080d] p-3.5 md:col-span-5">
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-sky-300">
                          Host Proxy Plane
                        </span>
                        <span className="rounded border border-sky-400/25 bg-sky-400/10 px-1.5 py-0.5 font-mono text-[9.5px] text-sky-300">
                          :8787
                        </span>
                      </div>
                      <p className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                        Read-only gateway · holds credentials
                      </p>

                      <div className="mt-3 space-y-2.5">
                        <button
                          type="button"
                          onClick={() => setSelectedLayer('data-proxy')}
                          className={zoneClass('data-proxy', 'sky')}
                        >
                          <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-[#eef1f6]">
                            <Network className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                            <span>Data Proxy · SSRF · x402</span>
                          </div>
                          <div className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                            403 write-RPC · &le;$0.25/call · &le;$5/day
                          </div>
                        </button>

                        <button
                          type="button"
                          onClick={() => setSelectedLayer('quarantine')}
                          className={zoneClass('quarantine', 'amber')}
                        >
                          <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-[#eef1f6]">
                            <ShieldCheck className="h-3.5 w-3.5 text-amber-400" aria-hidden="true" />
                            <span>Q1 Narrative Quarantine</span>
                          </div>
                          <div className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                            Sanitizes untrusted text · severed from verifiers
                          </div>
                        </button>

                        <button
                          type="button"
                          onClick={() => setSelectedLayer('mcp-lock')}
                          className={zoneClass('mcp-lock', 'sky')}
                        >
                          <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-[#eef1f6]">
                            <FileLock2 className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                            <span>mcp-lock.json Pinning</span>
                          </div>
                          <div className="mt-1 font-mono text-[10.5px] text-[#8490a6]">
                            Fail-closed SHA-256 tool schema lock
                          </div>
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Active Layer Invariant Detail */}
                <div className="mt-4 rounded-xl border border-white/[0.08] bg-[#06080d] p-4">
                  <motion.div
                    key={active.id}
                    initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="rounded border border-white/[0.12] bg-[#111622] px-2 py-0.5 font-mono text-[10.5px] font-medium text-[#eef1f6]">
                          {active.gate}
                        </span>
                        <span className="font-mono text-[11px] text-[#8490a6]">
                          {active.plane}
                        </span>
                      </div>
                      <code className="break-all font-mono text-[11px] text-[#8490a6] sm:break-normal">
                        {active.modulePath}
                      </code>
                    </div>

                    <h4 className="mt-3 text-[15px] font-semibold text-[#eef1f6]">
                      {active.title}
                    </h4>

                    <ul className="mt-2 space-y-1.5">
                      {active.invariants.map((item) => (
                        <li
                          key={item}
                          className="flex items-start gap-2 text-[13px] leading-[1.5] text-[#b6c0d2]"
                        >
                          <span
                            className="mt-2 h-1 w-1 shrink-0 rounded-full bg-emerald-400"
                            aria-hidden="true"
                          />
                          <span>{item}</span>
                        </li>
                      ))}
                    </ul>

                    <div className="mt-3 rounded-lg border border-white/[0.07] bg-[#04060a] px-3 py-2 font-mono text-[11px]">
                      <div className="truncate text-[#8490a6]">
                        $ {active.proofCommand}
                      </div>
                      <div className="mt-1 text-emerald-300">
                        → {active.proofResult}
                      </div>
                    </div>
                  </motion.div>
                </div>
              </div>

              {/* Right 5 cols — 6 Defense-Layer Selector Buttons */}
              <div
                role="tablist"
                aria-label="Air-Gapped Security Defense Layers"
                className="flex flex-col gap-2 lg:col-span-5"
              >
                {layers.map((layer) => {
                  const isSelected = layer.id === selectedLayer;
                  return (
                    <button
                      key={layer.id}
                      type="button"
                      role="tab"
                      aria-selected={isSelected}
                      onClick={() => setSelectedLayer(layer.id)}
                      className={[
                        'relative w-full rounded-xl border p-3.5 text-left transition-colors duration-200',
                        isSelected
                          ? 'border-white/[0.20] bg-[#111622] text-[#eef1f6]'
                          : 'border-white/[0.08] bg-[#070a11] text-[#b6c0d2] hover:border-white/[0.15]',
                      ].join(' ')}
                    >
                      {isSelected ? (
                        <motion.span
                          layoutId="security-layer-pill"
                          transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                          className="pointer-events-none absolute inset-0 rounded-xl border border-white/[0.22]"
                        />
                      ) : null}

                      <div className="relative z-10 flex items-center justify-between gap-2">
                        <span className="text-[13.5px] font-semibold text-[#eef1f6]">
                          {layer.title}
                        </span>
                        <span
                          className={[
                            'shrink-0 rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium',
                            layer.tone === 'rose'
                              ? 'border-rose-500/30 bg-rose-500/10 text-rose-300'
                              : layer.tone === 'amber'
                                ? 'border-amber-500/30 bg-amber-500/10 text-amber-300'
                                : layer.tone === 'sky'
                                  ? 'border-sky-400/30 bg-sky-400/10 text-sky-300'
                                  : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300',
                          ].join(' ')}
                        >
                          {layer.gate}
                        </span>
                      </div>
                      <p className="relative z-10 mt-1 font-mono text-[11px] leading-[1.45] text-[#8490a6]">
                        {layer.shortDesc}
                      </p>
                    </button>
                  );
                })}
              </div>
            </div>
          </ExpandableProof>
        </div>
      </div>
    </section>
  );
}
