export type CockpitSurface = 'trade' | 'portfolio' | 'lab' | 'arena';
export type ChartInterval = '15m' | '1h' | '4h';

export interface OverviewData {
  protocols_total: number;
  verified_receipts: number;
  total_receipts?: number;
  gate_d2_passed: number;
  auth_enabled: boolean;
  storage_backend?: string;
  ledger: {
    intact: boolean;
    commits: number;
    resolved: number;
    brier_model?: string | null;
    bss?: string | null;
    kish_n_eff?: string | null;
  };
  budget: {
    day_utc: string;
    estimated_cost_usd: number;
    hard_cap_usd: number;
    calls_count: number;
  };
  watchdog: {
    total_events: number;
    zero_llm_filter_pct: number;
    emitted_alerts: number;
    false_positive_pct: number;
  };
  ratchet: {
    n_trials_cumulative: number;
    candidates: Array<{
      candidate_id: string;
      trial_number: number;
      status: string;
      created_at_utc: string;
      resolved_pairs: number;
    }>;
  };
}

export interface WorkerHealth {
  backend: string;
  external_worker_mode: boolean;
  in_process_watchdog_running: boolean;
  worker_alive: boolean;
  heartbeat_utc: string | null;
  heartbeat_age_sec: number | null;
  worker_detail?: {
    ws?: {
      connected?: boolean;
      messages_received?: number;
      last_tick_utc?: string | null;
      last_error?: string | null;
    };
    trigger_checks?: number;
    marks_persisted?: number;
    scans_completed?: number;
  } | null;
}

export interface OpportunitySetup {
  setup_id: string;
  asset_symbol: string;
  protocol_slug: string | null;
  display_name: string;
  linkage_status: string;
  direction: string;
  primary_engine: string;
  engines_fired: string[];
  score: string;
  sub_scores: Record<string, string>;
  horizon: string;
  reference_price_usd: string | null;
  btc_benchmark_price_usd: string | null;
  day_volume_usd: string | null;
  depth_2pct_usd: string | null;
  why_now: string;
  invalidation: {
    condition: string;
    metric?: string;
    threshold_value?: string;
    horizon_days?: number;
  };
  invalidation_price_usd?: string | null;
  tp1_price_usd?: string | null;
  target_price_usd?: string | null;
  bear_risk: string | null;
  bear_gate_d2_passed: boolean;
  cex_flow_shadow_note?: string | null;
  unlock_warning?: string | null;
  unlock_days_away?: number | null;
  unlock_pct_supply?: string | null;
  receipt_ids: string[];
  metrics: Record<string, string>;
  venue_links: Record<string, string>;
  traps_detected: string[];
  locked_in_ledger: boolean;
  ledger_commit_hash?: string | null;
  created_at_utc: string;
  resolve_at_utc: string;
  btc_regime?: string | null;
}

export interface OpportunitiesResponse {
  last_scan_utc: string | null;
  public_readonly: boolean;
  daily_alerts_used: number;
  daily_alerts_cap: number;
  total_setups: number;
  returned_setups: number;
  actionable_count: number;
  alert_grade_count: number;
  locked_count: number;
  top_setups: OpportunitySetup[];
  setups: OpportunitySetup[];
}

export interface ChartCandle {
  time: number;
  t: number;
  T?: number;
  iso: string;
  o: string;
  h: string;
  l: string;
  c: string;
  v: string;
}

export interface ChartPayload {
  symbol: string;
  source: string;
  interval: ChartInterval;
  hours: number;
  latest_price: string | null;
  change_period_pct: string | null;
  change_since_ref_pct: string | null;
  high_period: string | null;
  low_period: string | null;
  invalidation_price_usd: string | null;
  candles: ChartCandle[];
  indicators?: {
    ema20?: Array<{ time: number; value: string }>;
    ema50?: Array<{ time: number; value: string }>;
    vwap?: Array<{ time: number; value: string }>;
  };
}

export interface JournalTrade {
  trade_id: string;
  setup_id: string | null;
  asset_symbol: string;
  protocol_slug: string | null;
  display_name: string;
  direction: string;
  entry_price_usd: string;
  invalidation_price_usd: string | null;
  initial_stop_price_usd?: string | null;
  tp1_price_usd: string | null;
  target_price_usd: string | null;
  peak_favorable_price_usd?: string | null;
  stop_ratchet_stage?: string | null;
  size_usd: string | null;
  remaining_size_usd?: string | null;
  trade_mode: string;
  primary_engine?: string | null;
  notes: string;
  status: string;
  opened_at_utc: string;
  closed_at_utc: string | null;
  exit_price_usd: string | null;
  live_price_usd?: string | null;
  unrealized_pnl_pct?: string | null;
  unrealized_pnl_usd?: string | null;
  realized_pnl_pct: string | null;
  realized_pnl_usd: string | null;
  tp1_hit_at_utc?: string | null;
  tp1_realized_usd?: string | null;
  fee_usd?: string | null;
  funding_usd?: string | null;
  exit_reason?: string | null;
}

export interface JournalSummary {
  total_count?: number;
  open_count: number;
  closed_count: number;
  wins: number;
  losses?: number;
  win_rate_pct: string | null;
  total_realized_pnl_usd: string | null;
  total_unrealized_pnl_usd: string | null;
  total_pnl_usd?: string | null;
  total_combined_pnl_usd?: string | null;
  avg_realized_pnl_pct?: string | null;
  avg_realized_return_pct?: string | null;
}

export interface JournalResponse {
  as_of_utc?: string;
  trades: JournalTrade[];
  taken_setup_ids?: string[];
  auto_paper_enabled?: boolean;
  summary: JournalSummary;
}

export interface WsLiveTick {
  type: 'tick' | 'pong';
  ts_utc: string;
  marks?: Record<string, string>;
  marks_total?: number;
  private_journal_redacted?: boolean;
  journal_summary?: JournalSummary | null;
  open_trades?: JournalTrade[] | null;
  worker?: {
    backend: string;
    worker_alive: boolean;
    heartbeat_age_sec: number | null;
    ws_connected: boolean;
  };
}

export interface EngineAttributionRow {
  engine: string;
  direction?: string | null;
  total_calls: number;
  open_calls?: number;
  resolved_calls: number;
  win_rate_pct: string | null;
  avg_raw_return_pct: string | null;
  avg_excess_vs_btc_pct: string | null;
  exec_win_rate_pct?: string | null;
  avg_exec_return_pct?: string | null;
  profit_factor?: string | null;
  quarantined?: boolean;
  status: string;
}

export interface EnginePerformanceResponse {
  ledger_intact: boolean;
  total_locked_setups: number;
  total_resolved_setups: number;
  engines: EngineAttributionRow[];
  engine_legs: EngineAttributionRow[];
  leg_policies: Array<{
    engine: string;
    direction: string;
    source: string;
    mode: string;
    resolved_n: number;
    avg_exec_return_pct: string | null;
    win_rate_pct: string | null;
    reason: string;
  }>;
  recent_resolutions: Array<Record<string, unknown>>;
}

export interface SplitMetrics {
  n_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: string;
  avg_exec_return_pct: string;
  median_exec_return_pct: string;
  cumulative_return_pct: string;
  profit_factor: string | null;
  max_drawdown_pct: string;
  sharpe_proxy: string;
}

export interface ScorerWeights {
  whale_mult: string;
  fee_mult: string;
  gov_mult: string;
  cex_mult: string;
  regime_align_bonus: string;
  min_score_threshold: string;
}

export interface WalkForwardBacktestReport {
  run_id: string;
  ran_at_utc: string;
  gate_v5_1_zero_llm_replay: boolean;
  data_source: string;
  applied_horizon_mode: string;
  snapshots_scanned: number;
  evaluable_trades: number;
  purged_train_count: number;
  train_ratio_pct: string;
  horizon_hours: number;
  cooldown_hours: number;
  baseline_weights: ScorerWeights;
  calibrated_weights: ScorerWeights;
  train_baseline_metrics: SplitMetrics;
  train_calibrated_metrics: SplitMetrics;
  oos_baseline_metrics: SplitMetrics;
  oos_calibrated_metrics: SplitMetrics;
  oos_return_delta_pct: string;
  calibration_applied: boolean;
  feature_ics: Array<{
    feature_name: string;
    sample_n: number;
    spearman_ic: string;
    top_half_avg_return_pct: string;
    bottom_half_avg_return_pct: string;
    monotonic_spread_pct: string;
  }>;
  by_engine_oos: Array<{
    engine: string;
    n_trades: number;
    win_rate_pct: string;
    avg_exec_return_pct: string;
    profit_factor: string | null;
  }>;
}

export interface BacktestStatusResponse {
  gate_v5_1_zero_llm_replay: boolean;
  feature_snapshot_count: number;
  resolved_ledger_count: number;
  eligible_purged_train_count: number;
  ready_for_calibration: boolean;
  latest_report: WalkForwardBacktestReport | null;
}

export interface WalletPosition {
  wallet_id?: string;
  wallet_label?: string;
  symbol: string;
  protocol_slug: string | null;
  venue: string;
  chain_id: string;
  position_type: string;
  side: string;
  quantity: string;
  entry_price_usd: string | null;
  mark_price_usd: string | null;
  notional_usd: string;
  unrealized_pnl_usd: string;
  leverage: string;
  liquidation_price_usd: string | null;
  liquidation_distance_pct: string | null;
}

export interface WalletLink {
  wallet_id: string;
  label: string;
  chain_type: 'hyperliquid' | 'evm' | 'solana';
  address: string;
  created_at_utc: string;
  last_synced_utc: string | null;
  snapshot: {
    equity_usd: string;
    withdrawable_usd: string;
    total_notional_usd: string;
    margin_used_usd: string;
    positions: WalletPosition[];
    partial_sync?: boolean;
    errors?: string[];
  } | null;
}

export interface PortfolioRiskSummary {
  wallet_count: number;
  synced_wallet_count: number;
  total_equity_usd: string;
  gross_exposure_usd: string;
  long_exposure_usd: string;
  short_exposure_usd: string;
  net_exposure_usd: string;
  net_beta_pct: string;
  leverage_ratio: string;
  total_unrealized_pnl_usd: string;
  liquidation_alerts: Array<{
    wallet_label: string;
    symbol: string;
    side: string;
    notional_usd: string;
    mark_price_usd: string | null;
    liquidation_price_usd: string | null;
    liquidation_distance_pct: string;
    severity: 'critical' | 'warn';
  }>;
  concentration_alerts: Array<{
    symbol: string;
    notional_usd: string;
    share_pct: string;
    severity: 'critical' | 'warn';
  }>;
  unlock_overlaps: Array<{
    symbol: string;
    held_notional_usd: string;
    unlock_days_away: number;
    unlock_pct_supply: string | null;
    unlock_warning: string | null;
  }>;
  contagion_blast_radius: Array<{
    origin_node: string;
    affected_count: number;
    affected_protocols: string[];
    weighted_exposure_at_risk_usd: string;
    max_hop: number;
  }>;
  positions: WalletPosition[];
}

export interface WalletsResponse {
  read_only_only: boolean;
  wallets: WalletLink[];
  risk_summary: PortfolioRiskSummary;
  sync_errors?: string[];
}

export interface ProtocolItem {
  slug: string;
  name: string;
  category: string;
  tier: string;
  chain_id: string;
  chain_label: string;
  token_address: string;
  tradoor_deep_link: string | null;
  receipts_verified: number;
  receipts_total: number;
  has_dossier: boolean;
  has_court: boolean;
  active_claims: number;
  net_tvl_usd: string | null;
  annualized_fees_usd: string | null;
  sell_impact_250k_bps: string | null;
  net_lp_yield_apr_pct?: string | null;
  lvr_bleeding_flag?: boolean;
  health: 'verified' | 'warn' | 'critical';
  risk_label: string;
  portfolio_status: string | null;
}

export interface EvidenceReceiptItem {
  receipt_id: string;
  verifier_name: string;
  source_id: string;
  status: string;
  block_or_bar_ts: string;
  failure_reason: string | null;
  raw_payload_sha256: string;
  extracted_metrics: Record<string, string>;
}

export interface LvrAuditSummary {
  receipt_id: string;
  observed_at_utc: string;
  is_fresh?: boolean;
  status: 'ok' | 'warn' | 'crit' | string;
  verdict: string;
  explanation: string;
  lvr_bleeding_flag: boolean;
  emissions_masking_lvr_flag: boolean;
  pool_count_audited: number;
  audited_tvl_usd: string | null;
  audited_tvl_display: string;
  top_pool_symbol: string | null;
  top_pool_chain: string | null;
  top_pool_tvl_usd: string | null;
  top_pool_tvl_display: string;
  top_pool_fee_tier_bps: string | null;
  chain_block_time_sec: string | null;
  gas_delta_bps: string | null;
  avg_fee_tier_bps: string | null;
  realized_vol_ann_pct: string | null;
  gross_fee_apr_pct: string | null;
  reward_emissions_apr_pct: string | null;
  frictionless_lvr_apr_pct: string | null;
  adjusted_lvr_apr_pct: string | null;
  arb_fee_recapture_apr_pct: string | null;
  total_lvr_apr_pct: string | null;
  net_lp_yield_apr_pct: string | null;
  ci_band_half_width_pct: string | null;
  ci_concentration_mult: string | null;
  ci_breakeven_fee_apr_pct: string | null;
  ci_expected_exit_days: string | null;
}

export interface ProtocolDetail {
  protocol: {
    slug: string;
    name: string;
    category: string;
    chain_id: string;
    token_address: string;
  };
  tradoor_deep_link: string | null;
  portfolio_status: string | null;
  investor_summary: {
    risk_level: 'low' | 'caution' | 'high';
    chain_label: string;
    headline: string;
    checks: Array<{
      key: string;
      title: string;
      question?: string;
      status: string;
      verdict: string;
      detail: string;
      receipt_id?: string | null;
    }>;
  };
  lvr_audit?: LvrAuditSummary | null;
  lvr_auditable?: boolean;
  kpis: Record<string, string | null>;
  dossier_markdown: string;
  dossier_gate_d2_passed: boolean;
  receipts_fresh_now: boolean;
  court_markdown: string;
  receipts: EvidenceReceiptItem[];
  simulation: {
    calc_receipt_id: string;
    scenarios: Array<{
      scenario_name: string;
      projected_net_fees_usd: string;
      projected_unlock_sell_usd: string;
      net_flow_balance_usd: string;
      projected_tvl_usd: string;
      estimated_exit_slippage_display: string;
      solvency_flag: string;
    }>;
  } | null;
}

export interface ContagionResponse {
  origin: string;
  elapsed_ms: number;
  hits: Array<{
    target_protocol: string;
    hop_depth: number;
    compounded_exposure: number;
    dependency_path: string;
    dependency_types: string;
  }>;
  chokepoints: Array<{
    node: string;
    exposed_count: number;
    cumulative_exposure: number;
  }>;
}

export interface PortfolioResponse {
  counts: {
    total: number;
    holding: number;
    watching: number;
    high: number;
    caution: number;
    low: number;
  };
  holdings: Array<{
    protocol_slug: string;
    name: string;
    status: string;
    notes: string;
    risk_level: string;
    risk_label: string;
    headline: string;
    chain_label: string;
  }>;
  shared_domino_risks: Array<{
    chokepoint: string;
    affected_protocols: string[];
    affected_count: number;
    max_exposure_pct?: string;
  }>;
}

export interface CompareMetricCell {
  display: string;
  sub?: string;
  status?: string;
  receipt_id?: string | null;
}

export interface CompareMatrixResponse {
  slugs: string[];
  protocols: Array<{
    slug: string;
    name: string;
    risk_label: string;
    chain_label: string;
    metrics: Record<string, CompareMetricCell>;
  }>;
  leaders: Record<string, string | null>;
}

export interface WatchdogStatusResponse {
  running: boolean;
  scope: string;
  interval_sec: number;
  cycles_completed: number;
  last_run_utc: string | null;
  last_error: string | null;
  activity: Array<{
    source?: string;
    scope?: string;
    protocols?: number;
    admitted?: number;
    alerts_sent?: number;
    ts_utc?: string;
  }>;
  worker?: WorkerHealth;
}

export interface ArenaEquityPoint {
  day_utc: string;
  equity_usd: string;
}

export interface ArenaLeaderboardRow {
  cohort_id: string;
  display_name: string;
  paper_ref: string | null;
  paradigm: 'TAKER_SWING' | 'BENCHMARK' | string;
  strategy_key: string;
  parent_cohort_id: string | null;
  status: string;
  trial_number: number;
  config_sha256: string;
  registered_at_utc: string;
  starting_equity_usd: string;
  equity_usd: string;
  realized_pnl_usd: string;
  unrealized_pnl_usd: string;
  net_return_pct: string;
  delta_vs_control_pct: string;
  annualized_sharpe: string;
  max_drawdown_pct: string;
  fee_funding_drag_usd: string;
  fee_funding_drag_pct: string;
  cumulative_fees_usd: string;
  cumulative_funding_usd: string;
  stress_2x_net_pct: string;
  soak_days: number;
  regimes_covered: number;
  n_trades_open: number;
  n_trades_closed: number;
  win_rate_pct: string | null;
  kish_n_eff_2d: string;
  kish_n_eff_asset: string;
  kish_n_eff_epoch: string;
  btc_beta: string | null;
  btc_alpha_daily_pct: string | null;
  btc_beta_r2: string | null;
  paired_days: number;
  hac_t_stat: string;
  one_sided_p_value: string;
  bh_fdr_q: string | null;
  dsr_probability: string;
  is_noise_locked: boolean;
  verdict: string;
  promotion_gates: {
    soak_45d_2regimes: boolean;
    kish_2d_40: boolean;
    bh_fdr_and_dsr: boolean;
    beta_stress_dd: boolean;
  };
}

export interface ArenaOverviewResponse {
  as_of_utc: string;
  n_trials_cumulative: number;
  execution_cost_bps: string;
  noise_guardrail: { min_soak_days: number; min_kish_n_eff_2d: number };
  promotion_gate_thresholds: {
    min_soak_days: number;
    min_regimes: number;
    min_kish_n_eff_2d: number;
    max_bh_fdr_q: string;
    min_dsr: string;
    max_beta_r2: string;
    max_dd_vs_control_mult: string;
  };
  summary: {
    total_cohorts: number;
    active_cohorts: number;
    promotion_eligible_count: number;
    control_equity_usd: string;
    control_net_return_pct: string;
  };
  wave2_telemetry?: {
    updated_at_utc: string | null;
    btc_regime: string;
    l2_verified_coins: number;
    mmhp_coins_monitored: number;
    mmhp_evaluated_coins: number;
    mmhp_flagged_coins: string[];
    arena_soak_days: number;
    amsa_min_soak_days: number;
    amsa_gate_status: string;
  };
  leaderboard: ArenaLeaderboardRow[];
  equity_curves: Record<string, ArenaEquityPoint[]>;
}

export interface ArenaTradeItem {
  trade_id: string;
  cohort_id: string;
  setup_id: string | null;
  asset_symbol: string;
  display_name: string;
  direction: string;
  entry_price_usd: string;
  invalidation_price_usd: string | null;
  initial_stop_price_usd: string | null;
  tp1_price_usd: string | null;
  target_price_usd: string | null;
  stop_ratchet_stage: string;
  size_usd: string;
  remaining_size_usd: string;
  primary_engine: string | null;
  btc_regime_at_entry: string | null;
  decision_meta: Record<string, unknown>;
  status: string;
  opened_at_utc: string;
  closed_at_utc: string | null;
  exit_price_usd: string | null;
  live_price_usd?: string | null;
  unrealized_pnl_pct?: string | null;
  unrealized_pnl_usd?: string | null;
  accrued_funding_usd?: string | null;
  tp1_hit_at_utc: string | null;
  tp1_realized_usd: string | null;
  fee_usd: string | null;
  funding_usd: string | null;
  realized_pnl_pct: string | null;
  realized_pnl_usd: string | null;
  exit_reason: string | null;
}

export interface ArenaCohortDetailResponse {
  as_of_utc: string;
  cohort: {
    cohort_id: string;
    display_name: string;
    paper_ref: string | null;
    paradigm: string;
    strategy_key: string;
    parent_cohort_id: string | null;
    config: Record<string, unknown>;
    config_sha256: string;
    starting_equity_usd: string;
    status: string;
    trial_number: number;
    registered_at_utc: string;
  };
  summary: ArenaLeaderboardRow | null;
  daily_nav: Array<{
    day_utc: string;
    equity_usd: string;
    daily_return_pct: string;
    realized_pnl_usd: string;
    unrealized_pnl_usd: string;
    cumulative_fees_usd: string;
    cumulative_funding_usd: string;
    ce_risk_haircut_usd: string | null;
    btc_regime: string;
    open_positions: number;
  }>;
  regime_attribution: Array<{
    btc_regime: string;
    trades: number;
    wins: number;
    win_rate_pct: string;
    net_pnl_usd: string;
  }>;
  score_band_attribution?: Array<{
    score_band: string;
    open_trades: number;
    closed_trades: number;
    wins: number;
    win_rate_pct: string | null;
    realized_pnl_usd: string;
    unrealized_pnl_usd: string | null;
    accrued_funding_usd?: string;
    net_pnl_usd: string | null;
    missing_mark_trades?: number;
    valuation_complete?: boolean;
  }>;
  trades: ArenaTradeItem[];
}
