import { useMemo, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import {
  BellOff,
  BellRing,
  CheckCircle2,
  Filter,
  GitPullRequest,
  Lock,
  Radar,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import {
  STAGGER,
  TRANSITION_ENTER,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';
import {
  AnimatedMetric,
  ExpandableProof,
  Reveal,
  SectionHeader,
} from '../motion/primitives';
import { FALLBACK_SHOWCASE, type LabSectionProps } from '../data/showcaseData';

/* -------------------------------------------------------------------------- */
/*  Left Panel: Interactive "3 AM Noise Test" (Tier-0 Smart Filter)           */
/* -------------------------------------------------------------------------- */

interface AlertEventItem {
  id: string;
  protocol: string;
  headline: string;
  receiptId: string;
  noiseCategory: 'market_beta' | 'exchange_transfer' | 'minor_drift' | 'real_liquidity' | 'admin_change';
  mutedTag: string;
  leakedTag: string;
  explanationMuted: string;
  explanationLeaked: string;
}

const ALERT_EVENTS: AlertEventItem[] = [
  {
    id: 'evt-aave-tvl',
    protocol: 'Aave',
    headline: 'Deposits dipped 4.6% while Bitcoin fell 4.2% overnight',
    receiptId: 'E-5ed880888925',
    noiseCategory: 'market_beta',
    mutedTag: 'Muted · Market Noise',
    leakedTag: 'False Alarm · Market Move',
    explanationMuted:
      'Crux saw Aave’s 4.6% dip simply mirrored Bitcoin’s 4.2% drop (only 0.44% unique movement) and stayed silent—saving you a 3 AM wake-up.',
    explanationLeaked:
      'A standard alert app ignores Bitcoin’s drop and wakes you up for routine market-wide movement.',
  },
  {
    id: 'evt-uni-sweep',
    protocol: 'Uniswap',
    headline: '$18.4M moved between Coinbase and Binance hot wallets',
    receiptId: 'E-81c92a4f0e11',
    noiseCategory: 'exchange_transfer',
    mutedTag: 'Muted · Exchange Transfer',
    leakedTag: 'False Alarm · Whale Transfer',
    explanationMuted:
      'Crux recognized an internal hot-to-cold custody rebalance between known exchange wallets and muted it automatically.',
    explanationLeaked:
      'Standard whale trackers blast an urgent alert on routine exchange wallet housekeeping.',
  },
  {
    id: 'evt-lido-depth',
    protocol: 'Lido',
    headline: 'Orderbook depth shifted 3.1% within normal daily range',
    receiptId: 'E-41a7e88d3b20',
    noiseCategory: 'minor_drift',
    mutedTag: 'Muted · Minor Move',
    leakedTag: 'False Alarm · Minor Drift',
    explanationMuted:
      'A 3.1% intraday shift falls well below unusual volatility thresholds (Z = 1.84 < 3.0), so Crux logs it quietly.',
    explanationLeaked:
      'Simple percentage triggers ping your phone even when liquidity is behaving completely normally.',
  },
  {
    id: 'evt-pendle-drain',
    protocol: 'Pendle',
    headline: 'Exit liquidity plunged 14.8%—far worse than Bitcoin',
    receiptId: 'E-65065b773aff',
    noiseCategory: 'real_liquidity',
    mutedTag: 'Alert Sent · Real Liquidity Drop',
    leakedTag: 'Alert Sent · Real Liquidity Drop',
    explanationMuted:
      'Genuine protocol-specific shock (9.76% beyond Bitcoin’s move). Crux verifies the receipt, updates your report, and sends one crisp alert.',
    explanationLeaked:
      'Real risk—but buried inside 3 false alarms so it’s easy to ignore or sleep through.',
  },
  {
    id: 'evt-pyusd-mint',
    protocol: 'PYUSD Solana',
    headline: 'Token contract retains active mint & freeze switches',
    receiptId: 'E-464e403ce109',
    noiseCategory: 'admin_change',
    mutedTag: 'Urgent · Contract Admin Risk',
    leakedTag: 'Urgent · Contract Admin Risk',
    explanationMuted:
      'Security-critical contract control changes bypass every mute rule immediately and trigger a full Blind Trial review.',
    explanationLeaked:
      'Critical control-plane warning—buried alongside noisy market-drop pings.',
  },
];

/* -------------------------------------------------------------------------- */
/*  Right Panel: Honest Accuracy Scoreboard + Prospective Shadow Ratchet      */
/* -------------------------------------------------------------------------- */

type ScoreboardStateId = 'blocked' | 'approved';

interface ScoreboardSnapshot {
  id: ScoreboardStateId;
  tabLabel: string;
  candidateId: string;
  approvedForPr: boolean;
  // Plain-English front metrics
  independentCalls: number;
  requiredCalls: number;
  edgeOverMarketPct: number;
  calibrationAccuracyPct: number;
  headlineStatus: string;
  explanation: string;
  // Exact statistical proof tucked inside ExpandableProof (exact Murphy identity)
  nResolved: number;
  nTrialsCumulative: number;
  kishNeff: number;
  brierModel: number;
  brierBaseline: number;
  bssChallenger: number;
  bssChampion: number;
  ece10Bin: number;
  dsrProbability: number;
  murphyReliability: number;
  murphyResolution: number;
  murphyUncertainty: number;
  btcBetaVarSharePct: number;
  headlineAblatedBss: number;
}

const SCOREBOARD_STATES: Record<ScoreboardStateId, ScoreboardSnapshot> = {
  blocked: {
    id: 'blocked',
    tabLabel: 'Early Test (Blocked)',
    candidateId: 'cand-20261214-t14',
    approvedForPr: false,
    independentCalls: 18,
    requiredCalls: 40,
    edgeOverMarketPct: 3.1,
    calibrationAccuracyPct: 92.6,
    headlineStatus: 'Upgrade Blocked — Needs More Real-World Proof',
    explanation:
      'Not enough independent forward calls yet. Crux refuses to test on past history and keeps this version in silent shadow mode.',
    nResolved: 38,
    nTrialsCumulative: 14,
    kishNeff: 24.6,
    brierModel: 0.2107,
    brierBaseline: 0.2246,
    bssChallenger: 0.0619,
    bssChampion: 0.094,
    ece10Bin: 0.0412,
    dsrProbability: 0.784,
    // Exact Murphy identity: 0.0245 - 0.0598 + 0.2460 = 0.2107
    murphyReliability: 0.0245,
    murphyResolution: 0.0598,
    murphyUncertainty: 0.246,
    btcBetaVarSharePct: 44.2,
    headlineAblatedBss: 0.039,
  },
  approved: {
    id: 'approved',
    tabLabel: 'Proven Edge (Ready to Approve)',
    candidateId: 'cand-20261216-t19',
    approvedForPr: true,
    independentCalls: 48,
    requiredCalls: 40,
    edgeOverMarketPct: 12.4,
    calibrationAccuracyPct: 96.8,
    headlineStatus: 'Ready for Human Review — Never Auto-Mutates',
    explanation:
      'Every accuracy and anti-luck check passed on fresh forward data. Even now, Crux opens a proposal and waits for human approval.',
    nResolved: 64,
    nTrialsCumulative: 19,
    kishNeff: 48.2,
    brierModel: 0.1926,
    brierBaseline: 0.2246,
    bssChallenger: 0.1425,
    bssChampion: 0.094,
    ece10Bin: 0.0284,
    dsrProbability: 0.974,
    // Exact Murphy identity: 0.0086 - 0.0620 + 0.2460 = 0.1926
    murphyReliability: 0.0086,
    murphyResolution: 0.062,
    murphyUncertainty: 0.246,
    btcBetaVarSharePct: 31.4,
    headlineAblatedBss: 0.118,
  },
};

export function WatchdogRatchetSection({ data = FALLBACK_SHOWCASE }: LabSectionProps) {
  const reduced = useReducedMotion();
  const [smartFilterOn, setSmartFilterOn] = useState<boolean>(true);
  const [selectedEventId, setSelectedEventId] = useState<string>('evt-aave-tvl');
  const [scoreboardState, setScoreboardState] = useState<ScoreboardStateId>('approved');

  const evaluatedRows = useMemo(() => {
    return ALERT_EVENTS.map((ev) => {
      const isRealRisk =
        ev.noiseCategory === 'real_liquidity' || ev.noiseCategory === 'admin_change';
      const wakesYouUp = isRealRisk || !smartFilterOn;
      const isFalseAlarm = !isRealRisk && !smartFilterOn;
      return {
        event: ev,
        isRealRisk,
        wakesYouUp,
        isFalseAlarm,
        badgeLabel: smartFilterOn ? ev.mutedTag : ev.leakedTag,
      };
    });
  }, [smartFilterOn]);

  const wakeUpCount = evaluatedRows.filter((r) => r.wakesYouUp).length;
  const falseAlarmCount = evaluatedRows.filter((r) => r.isFalseAlarm).length;
  const mutedCount = evaluatedRows.length - wakeUpCount;

  const selectedRow =
    evaluatedRows.find((r) => r.event.id === selectedEventId) ?? evaluatedRows[0];

  const decisionTraceText = smartFilterOn
    ? selectedRow.event.explanationMuted
    : selectedRow.event.explanationLeaked;

  const board = SCOREBOARD_STATES[scoreboardState];

  const statGates = [
    {
      label: 'Cluster-Adjusted Kish N_eff >= 40.0',
      value: board.kishNeff.toFixed(1),
      passed: board.kishNeff >= 40,
    },
    {
      label: `Challenger BSS > +0.08 & > Champion (+${board.bssChampion.toFixed(3)})`,
      value: `+${board.bssChallenger.toFixed(3)}`,
      passed: board.bssChallenger > 0.08 && board.bssChallenger > board.bssChampion,
    },
    {
      label: '10-Bin Expected Calibration Error (ECE < 0.05)',
      value: board.ece10Bin.toFixed(4),
      passed: board.ece10Bin < 0.05,
    },
    {
      label: `Deflated Sharpe Ratio >= 0.95 (N_trials=${board.nTrialsCumulative})`,
      value: board.dsrProbability.toFixed(3),
      passed: board.dsrProbability >= 0.95,
    },
    {
      label: 'Gate V5.2 Factor-Beta Audit (BTC Var <= 60%, Ablated BSS > 0)',
      value: `${board.btcBetaVarSharePct.toFixed(1)}% · +${board.headlineAblatedBss.toFixed(3)}`,
      passed: board.btcBetaVarSharePct <= 60 && board.headlineAblatedBss > 0,
    },
  ];

  return (
    <section
      id="watchdog"
      className="section-divider py-24 lg:py-32 relative"
      aria-label="Smart Alerts and Honest Track Record"
    >
      <div className="max-w-7xl mx-auto px-5 sm:px-6 lg:px-8">
        <SectionHeader
          eyebrow="Smart Alerts & Honest Track Record"
          title="Alerts that never spam you at 3 AM—and an AI that"
          accent="grades its own homework."
          description="Crux mutes routine Bitcoin swings so only real protocol risks wake you up, and locks every forecast so bad calls can’t vanish."
        />

        <div className="mt-10 grid grid-cols-1 xl:grid-cols-12 gap-6 items-stretch">
          {/* LEFT PANEL (6 cols): Interactive "3 AM Noise Test" */}
          <Reveal y={TRAVEL.md} className="xl:col-span-6 min-w-0 flex">
            <div className="stage-surface rounded-2xl p-5 sm:p-7 w-full flex flex-col justify-between">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2 pb-4 border-b border-white/[0.08]">
                  <div className="flex items-center gap-2.5">
                    <Radar className="w-4 h-4 text-[#34d399]" aria-hidden="true" />
                    <div>
                      <h3 className="text-[16px] font-semibold text-[#eef1f6]">
                        3 AM Noise Test
                      </h3>
                      <p className="text-[12.5px] text-[#8490a6]">
                        Monitoring {data.telemetry.protocol_count} protocols 24/7 at $0 AI cost
                      </p>
                    </div>
                  </div>
                </div>

                {/* Friendly Cue + Bitcoin Drop Toggle */}
                <div className="mt-4">
                  <div className="inline-flex items-center gap-2 text-[12px] text-[#8490a6] mb-2.5">
                    <span className="h-1.5 w-1.5 rounded-full bg-[#10b981]" aria-hidden="true" />
                    <span>Toggle to compare Crux against a noisy standard alert app</span>
                  </div>

                  <div className="rounded-xl bg-[#070a11] border border-white/[0.08] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                    <div className="flex items-start gap-2.5 min-w-0">
                      <Filter className="w-4 h-4 text-[#38bdf8] mt-0.5 shrink-0" aria-hidden="true" />
                      <div className="min-w-0">
                        <div className="text-[13.5px] font-semibold text-[#eef1f6]">
                          Scenario: Bitcoin drops 4.2% overnight
                        </div>
                        <p className="text-[12px] text-[#b6c0d2] mt-0.5">
                          {smartFilterOn ? (
                            <>
                              <span className="text-[#34d399] font-medium">
                                {mutedCount} false alarms muted
                              </span>{' '}
                              · Only{' '}
                              <span className="text-[#eef1f6] font-medium">
                                {wakeUpCount} real protocol risks
                              </span>{' '}
                              alert you.
                            </>
                          ) : (
                            <>
                              <span className="text-[#fbbf24] font-medium">
                                Standard app wakes you up {wakeUpCount} times
                              </span>{' '}
                              ({falseAlarmCount} false alarms).
                            </>
                          )}
                        </p>
                      </div>
                    </div>

                    <button
                      type="button"
                      role="switch"
                      aria-checked={smartFilterOn}
                      aria-label="Toggle Smart Noise Filter"
                      onClick={() => setSmartFilterOn((v) => !v)}
                      className={[
                        'shrink-0 inline-flex items-center gap-2 rounded-full px-3.5 py-2 text-[12px] font-medium border transition-colors duration-200 cursor-pointer',
                        smartFilterOn
                          ? 'bg-[#10b981]/12 text-[#34d399] border-[#10b981]/35'
                          : 'bg-[#f59e0b]/12 text-[#fbbf24] border-[#f59e0b]/35',
                      ].join(' ')}
                    >
                      <span
                        className={[
                          'h-2 w-2 rounded-full',
                          smartFilterOn ? 'bg-[#34d399]' : 'bg-[#fbbf24]',
                        ].join(' ')}
                      />
                      <span>
                        {smartFilterOn ? 'Smart Noise Filter: ON' : 'Standard Alert App'}
                      </span>
                    </button>
                  </div>
                </div>

                {/* 5 Clean Human Alert Rows */}
                <div
                  className="mt-4 space-y-2"
                  role="list"
                  aria-label="Simulated overnight alert feed"
                >
                  {evaluatedRows.map((row) => {
                    const selected = selectedRow.event.id === row.event.id;
                    return (
                      <motion.button
                        key={row.event.id}
                        type="button"
                        onClick={() => setSelectedEventId(row.event.id)}
                        animate={{ opacity: row.wakesYouUp ? 1 : 0.56 }}
                        transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                        className={[
                          'w-full text-left rounded-xl border px-4 py-3 transition-colors duration-200 cursor-pointer',
                          selected
                            ? 'bg-white/[0.06] border-white/22'
                            : 'bg-[#070a11] border-white/[0.07] hover:border-white/[0.15]',
                        ].join(' ')}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[13.5px] font-semibold text-[#eef1f6]">
                            {row.event.protocol}
                          </span>
                          <span
                            className={[
                              'inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-medium border shrink-0',
                              !row.wakesYouUp
                                ? 'bg-white/[0.04] text-[#8490a6] border-white/[0.10]'
                                : row.isFalseAlarm
                                  ? 'bg-[#f59e0b]/12 text-[#fbbf24] border-[#f59e0b]/35'
                                  : row.event.noiseCategory === 'admin_change'
                                    ? 'bg-[#f43f5e]/12 text-[#fb7185] border-[#f43f5e]/35'
                                    : 'bg-[#10b981]/12 text-[#34d399] border-[#10b981]/30',
                            ].join(' ')}
                          >
                            {!row.wakesYouUp ? (
                              <BellOff className="w-3 h-3" aria-hidden="true" />
                            ) : (
                              <BellRing className="w-3 h-3" aria-hidden="true" />
                            )}
                            <span>{row.badgeLabel}</span>
                          </span>
                        </div>
                        <p className="mt-1 text-[13px] text-[#b6c0d2] leading-[1.45]">
                          {row.event.headline}
                        </p>
                      </motion.button>
                    );
                  })}
                </div>

                {/* Dynamic Decision Explanation */}
                <motion.div
                  key={`${selectedRow.event.id}-${smartFilterOn}`}
                  initial={{ opacity: 0, y: reduced ? 0 : 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                  className="mt-3.5 rounded-xl bg-[#070a11] border border-white/[0.10] px-4 py-3 text-[13px] text-[#b6c0d2]"
                >
                  <div className="flex items-center justify-between gap-2 text-[11.5px] mb-1">
                    <span className="font-medium text-[#eef1f6]">
                      Why {selectedRow.event.protocol} was{' '}
                      {selectedRow.wakesYouUp
                        ? selectedRow.isFalseAlarm
                          ? 'a false alarm'
                          : 'flagged'
                        : 'muted'}
                    </span>
                    <span className="font-mono text-[11px] text-[#38bdf8]">
                      [{selectedRow.event.receiptId}]
                    </span>
                  </div>
                  <p className="leading-[1.55]">{decisionTraceText}</p>
                </motion.div>
              </div>

              {/* Clean Automatic Trap Filter Callout */}
              <div className="mt-5 pt-4 border-t border-white/[0.08] flex items-start gap-2.5 text-[12.5px] text-[#8490a6]">
                <ShieldCheck className="w-4 h-4 text-[#34d399] mt-0.5 shrink-0" aria-hidden="true" />
                <p className="leading-[1.5]">
                  <span className="text-[#eef1f6] font-medium">Automatic Trap Filter:</span>{' '}
                  High-conviction setups (0–100) are automatically screened for hidden admin keys, active mint switches, and thin orderbooks before locking forward-only.
                </p>
              </div>
            </div>
          </Reveal>

          {/* RIGHT PANEL (6 cols): Honest Accuracy Scoreboard */}
          <Reveal y={TRAVEL.md} delay={STAGGER} className="xl:col-span-6 min-w-0 flex">
            <div className="stage-surface rounded-2xl p-5 sm:p-7 w-full flex flex-col justify-between">
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2 pb-4 border-b border-white/[0.08]">
                  <div className="flex items-center gap-2.5">
                    <GitPullRequest className="w-4 h-4 text-[#38bdf8]" aria-hidden="true" />
                    <div>
                      <h3 className="text-[16px] font-semibold text-[#eef1f6]">
                        Honest Accuracy Scoreboard
                      </h3>
                      <p className="text-[12.5px] text-[#8490a6]">
                        Every call is locked ahead of time—zero deleting misses
                      </p>
                    </div>
                  </div>
                </div>

                {/* Friendly Cue + Segmented Toggle */}
                <div className="mt-4">
                  <div className="inline-flex items-center gap-2 text-[12px] text-[#8490a6] mb-2.5">
                    <span className="h-1.5 w-1.5 rounded-full bg-[#38bdf8]" aria-hidden="true" />
                    <span>Compare an early test upgrade against one that earned approval</span>
                  </div>

                  <div
                    className="grid grid-cols-2 gap-1.5 rounded-xl bg-[#070a11] border border-white/[0.08] p-1"
                    role="tablist"
                    aria-label="Compare AI upgrade approval states"
                  >
                    {(['blocked', 'approved'] as ScoreboardStateId[]).map((stateId) => {
                      const snap = SCOREBOARD_STATES[stateId];
                      const active = scoreboardState === stateId;
                      return (
                        <button
                          key={stateId}
                          type="button"
                          role="tab"
                          aria-selected={active}
                          onClick={() => setScoreboardState(stateId)}
                          className={[
                            'relative rounded-lg px-3 py-2 text-[12.5px] font-medium transition-colors duration-200 cursor-pointer',
                            active ? 'text-[#eef1f6]' : 'text-[#8490a6] hover:text-[#b6c0d2]',
                          ].join(' ')}
                        >
                          {active && (
                            <motion.span
                              layoutId="ratchet-state-pill"
                              transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                              className="absolute inset-0 rounded-lg bg-white/[0.08] border border-white/20 shadow-[inset_0_1px_0_0_rgba(255,255,255,0.10)]"
                            />
                          )}
                          <span className="relative z-10">{snap.tabLabel}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* 3 Clear Plain-English Accuracy Cards */}
                <div className="mt-5 space-y-3">
                  {/* 1. Independent Calls Verified */}
                  <div className="rounded-xl bg-[#070a11] border border-white/[0.08] p-4">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="text-[13px] font-medium text-[#b6c0d2]">
                        Independent Calls Verified
                      </span>
                      <div className="flex items-baseline gap-1.5">
                        <AnimatedMetric
                          value={board.independentCalls}
                          format={(n) => `${Math.round(n)}`}
                          className={
                            board.independentCalls >= board.requiredCalls
                              ? 'text-[22px] font-semibold text-[#34d399]'
                              : 'text-[22px] font-semibold text-[#fbbf24]'
                          }
                        />
                        <span className="font-mono text-[12px] text-[#8490a6]">
                          / {board.requiredCalls} required
                        </span>
                      </div>
                    </div>
                    <div className="mt-2.5 h-1.5 w-full rounded-full bg-white/[0.07] overflow-hidden">
                      <motion.div
                        className={
                          board.independentCalls >= board.requiredCalls
                            ? 'h-full rounded-full bg-[#10b981]'
                            : 'h-full rounded-full bg-[#f59e0b]'
                        }
                        initial={false}
                        animate={{
                          width: `${Math.min(100, (board.independentCalls / board.requiredCalls) * 100)}%`,
                        }}
                        transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                      />
                    </div>
                    <p className="mt-2 text-[12px] text-[#8490a6]">
                      Fresh out-of-sample predictions across separate protocols—no duplicate token inflation.
                    </p>
                  </div>

                  {/* 2. Edge Over Market Odds + 3. Calibration Accuracy */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div className="rounded-xl bg-[#070a11] border border-white/[0.08] p-4">
                      <div className="text-[12.5px] font-medium text-[#b6c0d2]">
                        Edge Over Market Odds
                      </div>
                      <AnimatedMetric
                        value={board.edgeOverMarketPct}
                        format={(n) => `+${n.toFixed(1)}%`}
                        className={
                          board.edgeOverMarketPct >= 8
                            ? 'mt-1.5 block text-[26px] font-semibold text-[#34d399]'
                            : 'mt-1.5 block text-[26px] font-semibold text-[#fbbf24]'
                        }
                      />
                      <p className="mt-1.5 text-[12px] text-[#8490a6] leading-[1.45]">
                        Skill gain over live Polymarket & Kalshi baseline odds.
                      </p>
                    </div>

                    <div className="rounded-xl bg-[#070a11] border border-white/[0.08] p-4">
                      <div className="text-[12.5px] font-medium text-[#b6c0d2]">
                        Calibration Accuracy
                      </div>
                      <AnimatedMetric
                        value={board.calibrationAccuracyPct}
                        format={(n) => `${n.toFixed(1)}%`}
                        className={
                          board.calibrationAccuracyPct >= 95
                            ? 'mt-1.5 block text-[26px] font-semibold text-[#38bdf8]'
                            : 'mt-1.5 block text-[26px] font-semibold text-[#fbbf24]'
                        }
                      />
                      <p className="mt-1.5 text-[12px] text-[#8490a6] leading-[1.45]">
                        When Crux says 70%, it happens ~70% of the time.
                      </p>
                    </div>
                  </div>
                </div>

                {/* Human Governance Outcome Banner */}
                <motion.div
                  key={board.id}
                  initial={{ opacity: 0.7 }}
                  animate={{ opacity: 1 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                  className={[
                    'mt-4 rounded-xl border px-4 py-3.5',
                    board.approvedForPr
                      ? 'bg-[#10b981]/10 border-[#10b981]/30'
                      : 'bg-[#f59e0b]/10 border-[#f59e0b]/30',
                  ].join(' ')}
                >
                  <div className="flex items-center gap-2 text-[13px] font-semibold">
                    {board.approvedForPr ? (
                      <ShieldCheck className="w-4 h-4 text-[#34d399] shrink-0" aria-hidden="true" />
                    ) : (
                      <ShieldAlert className="w-4 h-4 text-[#fbbf24] shrink-0" aria-hidden="true" />
                    )}
                    <span className={board.approvedForPr ? 'text-[#34d399]' : 'text-[#fbbf24]'}>
                      {board.headlineStatus}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[12.5px] leading-[1.55] text-[#b6c0d2]">
                    {board.explanation}
                  </p>
                </motion.div>
              </div>

              {/* Progressive Disclosure: Exact Murphy Decomposition & 5 Hard Statistical Gates */}
              <ExpandableProof
                label="Statistical Gate Details (Murphy Brier · BSS · ECE · Kish N_eff · DSR)"
                badge={`Gate V5.1 / V5.2 · ${board.candidateId}`}
                className="mt-5"
              >
                <div className="space-y-4 font-mono text-[11.5px]">
                  <div>
                    <div className="flex items-center justify-between text-[10.5px] uppercase tracking-[0.1em] text-[#8490a6] mb-2">
                      <span>Murphy (1973) Exact Identity</span>
                      <span className="text-[#38bdf8]">Brier = Rel − Res + Unc</span>
                    </div>
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                      <div className="rounded-lg bg-[#06080d] border border-white/[0.06] px-2.5 py-2">
                        <div className="text-[10px] text-[#8490a6]">Brier</div>
                        <div className="text-[#eef1f6] font-semibold mt-0.5">
                          {board.brierModel.toFixed(4)}
                        </div>
                      </div>
                      <div className="rounded-lg bg-[#06080d] border border-white/[0.06] px-2.5 py-2">
                        <div className="text-[10px] text-[#8490a6]">Reliability</div>
                        <div className="text-[#34d399] font-semibold mt-0.5">
                          {board.murphyReliability.toFixed(4)}
                        </div>
                      </div>
                      <div className="rounded-lg bg-[#06080d] border border-white/[0.06] px-2.5 py-2">
                        <div className="text-[10px] text-[#8490a6]">Resolution</div>
                        <div className="text-[#38bdf8] font-semibold mt-0.5">
                          {board.murphyResolution.toFixed(4)}
                        </div>
                      </div>
                      <div className="rounded-lg bg-[#06080d] border border-white/[0.06] px-2.5 py-2">
                        <div className="text-[10px] text-[#8490a6]">Uncertainty</div>
                        <div className="text-[#b6c0d2] font-semibold mt-0.5">
                          {board.murphyUncertainty.toFixed(4)}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    {statGates.map((g) => (
                      <div
                        key={g.label}
                        className="flex items-center justify-between gap-2 rounded-lg bg-[#06080d] border border-white/[0.06] px-3 py-1.5"
                      >
                        <span className="inline-flex items-center gap-2 text-[#b6c0d2] min-w-0 truncate">
                          {g.passed ? (
                            <CheckCircle2 className="w-3.5 h-3.5 text-[#34d399] shrink-0" />
                          ) : (
                            <XCircle className="w-3.5 h-3.5 text-[#fbbf24] shrink-0" />
                          )}
                          <span className="truncate">{g.label}</span>
                        </span>
                        <span
                          className={
                            g.passed ? 'text-[#34d399] shrink-0' : 'text-[#fbbf24] shrink-0'
                          }
                        >
                          {g.value}
                        </span>
                      </div>
                    ))}
                  </div>

                  <div className="flex items-center gap-1.5 text-[11px] text-[#8490a6]">
                    <Lock className="w-3 h-3 text-[#38bdf8] shrink-0" aria-hidden="true" />
                    <span>
                      Forward-only invariant: <code className="text-[#eef1f6]">LookaheadLeakageError</code> physically blocks historical back-replay.
                    </span>
                  </div>
                </div>
              </ExpandableProof>
            </div>
          </Reveal>
        </div>
      </div>
    </section>
  );
}
