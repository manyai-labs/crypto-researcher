import { useEffect, useState } from 'react';
import fallbackSnapshot from './fallbackSnapshot.json';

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
  status: 'VERIFIED' | 'UNVERIFIED';
  block_or_bar_ts: string;
  observed_at_utc: string;
  raw_payload_sha256: string;
  extracted_metrics: Record<string, string>;
}

export interface ContagionEdgeItem {
  source_node: string;
  target_protocol: string;
  dependency_type:
    | 'oracle'
    | 'collateral_lst_lrt'
    | 'stablecoin_backing'
    | 'bridge_custody'
    | 'shared_multisig'
    | 'governance_yield'
    | 'dex_liquidity'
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

export const FALLBACK_SHOWCASE: ShowcasePayload =
  fallbackSnapshot as unknown as ShowcasePayload;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isValidShowcasePayload(candidate: unknown): candidate is ShowcasePayload {
  if (!isPlainObject(candidate)) return false;
  const obj = candidate as Partial<ShowcasePayload>;
  return (
    typeof obj.schema_version === 'number' &&
    isPlainObject(obj.telemetry) &&
    typeof obj.telemetry.protocol_count === 'number' &&
    typeof obj.telemetry.verified_receipt_count === 'number' &&
    Array.isArray(obj.protocols) &&
    Array.isArray(obj.chains) &&
    Array.isArray(obj.categories) &&
    Array.isArray(obj.featured_receipts) &&
    isPlainObject(obj.contagion) &&
    Array.isArray(obj.contagion.edges)
  );
}

function normalizeHighlights(
  raw: Partial<ShowcaseProtocolHighlights> | null | undefined
): ShowcaseProtocolHighlights {
  const h = isPlainObject(raw) ? raw : {};
  return {
    net_tvl_usd: typeof h.net_tvl_usd === 'string' ? h.net_tvl_usd : null,
    fees_30d_usd: typeof h.fees_30d_usd === 'string' ? h.fees_30d_usd : null,
    sell_impact_250k_bps:
      typeof h.sell_impact_250k_bps === 'string' ? h.sell_impact_250k_bps : null,
    mid_price_usd: typeof h.mid_price_usd === 'string' ? h.mid_price_usd : null,
    is_upgradeable_proxy:
      typeof h.is_upgradeable_proxy === 'string' ? h.is_upgradeable_proxy : null,
    mint_authority_active:
      typeof h.mint_authority_active === 'string' ? h.mint_authority_active : null,
  };
}

function safeNonEmptyString(value: unknown, fallback: string): string {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value;
  }
  return fallback;
}

function normalizeShowcasePayload(json: ShowcasePayload): ShowcasePayload {
  const normalizedChains: ShowcaseChainSummary[] = json.chains
    .filter((c): c is ShowcaseChainSummary => isPlainObject(c) && typeof c.chain_id === 'string')
    .map((c) => ({
      chain_id: safeNonEmptyString(c.chain_id, 'unknown'),
      label: safeNonEmptyString(c.label, safeNonEmptyString(c.chain_id, 'Unknown')),
      count: typeof c.count === 'number' && Number.isFinite(c.count) ? c.count : 0,
    }));

  const normalizedCategories: ShowcaseCategorySummary[] = json.categories
    .filter((c): c is ShowcaseCategorySummary => isPlainObject(c) && typeof c.category === 'string')
    .map((c) => ({
      category: safeNonEmptyString(c.category, 'other'),
      count: typeof c.count === 'number' && Number.isFinite(c.count) ? c.count : 0,
    }));

  const normalizedProtocols: ShowcaseProtocol[] = json.protocols
    .filter((p): p is ShowcaseProtocol => isPlainObject(p) && typeof p.slug === 'string' && p.slug.trim().length > 0)
    .map((p) => {
      const chainId = safeNonEmptyString(p.chain_id, 'unknown');
      return {
        ...p,
        slug: p.slug.trim(),
        name: safeNonEmptyString(p.name, p.slug.trim()),
        category: safeNonEmptyString(p.category, 'other'),
        tier: safeNonEmptyString(p.tier, 'standard'),
        chain_id: chainId,
        chain_label: safeNonEmptyString(p.chain_label, chainId),
        token_address: safeNonEmptyString(p.token_address, ''),
        verified_receipts:
          typeof p.verified_receipts === 'number' && Number.isFinite(p.verified_receipts)
            ? p.verified_receipts
            : 0,
        total_receipts:
          typeof p.total_receipts === 'number' && Number.isFinite(p.total_receipts)
            ? p.total_receipts
            : 0,
        highlights: normalizeHighlights(p.highlights),
      };
    });

  const normalizedFeatured: FeaturedReceipt[] = json.featured_receipts
    .filter((r): r is FeaturedReceipt => isPlainObject(r) && typeof r.receipt_id === 'string')
    .map((r) => ({
      ...r,
      slug: safeNonEmptyString(r.slug, 'unknown'),
      protocol_name: safeNonEmptyString(r.protocol_name, safeNonEmptyString(r.slug, 'Protocol')),
      chain_id: safeNonEmptyString(r.chain_id, 'unknown'),
      chain_label: safeNonEmptyString(r.chain_label, safeNonEmptyString(r.chain_id, 'Unknown')),
      status: r.status === 'VERIFIED' ? 'VERIFIED' : 'UNVERIFIED',
      block_or_bar_ts: safeNonEmptyString(r.block_or_bar_ts, ''),
      raw_payload_sha256: safeNonEmptyString(r.raw_payload_sha256, ''),
      extracted_metrics: isPlainObject(r.extracted_metrics) ? r.extracted_metrics : {},
    }));

  return {
    ...json,
    chains: normalizedChains.length > 0 ? normalizedChains : FALLBACK_SHOWCASE.chains,
    categories:
      normalizedCategories.length > 0 ? normalizedCategories : FALLBACK_SHOWCASE.categories,
    protocols: normalizedProtocols,
    featured_receipts:
      normalizedFeatured.length > 0
        ? normalizedFeatured
        : FALLBACK_SHOWCASE.featured_receipts,
  };
}

export function useShowcaseData(): ShowcaseHookResult {
  const [data, setData] = useState<ShowcasePayload>(FALLBACK_SHOWCASE);
  const [isLive, setIsLive] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let mounted = true;

    async function load() {
      try {
        const response = await fetch('/api/public/showcase', {
          method: 'GET',
          headers: { Accept: 'application/json' },
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const json: unknown = await response.json();
        if (!isValidShowcasePayload(json)) {
          throw new Error('Malformed showcase payload');
        }
        if (mounted) {
          setData(normalizeShowcasePayload(json));
          setIsLive(true);
          setError(null);
        }
      } catch (err) {
        if (!mounted || (err instanceof DOMException && err.name === 'AbortError')) {
          return;
        }
        setError(err instanceof Error ? err.message : 'Unable to reach /api/public/showcase');
        setIsLive(false);
      } finally {
        if (mounted) {
          setIsLoading(false);
        }
      }
    }

    void load();

    return () => {
      mounted = false;
      controller.abort();
    };
  }, []);

  return { data, isLive, isLoading, error };
}

export function formatCompactUsd(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const num = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(num)) return String(raw);
  const abs = Math.abs(num);
  const sign = num < 0 ? '-' : '';
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(2)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(1)}K`;
  return `${sign}$${abs.toFixed(2)}`;
}

export function formatCategoryLabel(category: string): string {
  const map: Record<string, string> = {
    dex: 'DEX',
    lending: 'Lending',
    liquid_staking: 'Liquid Staking',
    perp_dex: 'Perp DEX',
    yield: 'Yield',
    dex_aggregator: 'DEX Aggregator',
    l2: 'Layer 2',
    restaking: 'Restaking',
    oracle_infra: 'Oracle Infra',
    stablecoin_defi: 'Stablecoin DeFi',
    stablecoin_lending: 'Stablecoin Lending',
    stablecoin_proxy: 'Stablecoin Proxy',
    stablecoin_control: 'Stablecoin Control',
    stablecoin_token2022: 'Token-2022 Stablecoin',
    synthetic_dollar: 'Synthetic Dollar',
    wrapped_btc: 'Wrapped BTC',
    rwa: 'RWA',
    rwa_lending: 'RWA Lending',
    rwa_benchmark: 'RWA Benchmark',
    bridge_infra: 'Bridge Infra',
    identity_infra: 'Identity Infra',
    depin: 'DePIN',
    l2_benchmark: 'L2 Benchmark',
    nft_dex: 'NFT DEX',
  };
  return map[category] ?? category.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function truncateAddress(address: string, head = 6, tail = 4): string {
  if (address.length <= head + tail + 3) return address;
  return `${address.slice(0, head)}…${address.slice(-tail)}`;
}

export function truncateHash(hash: string, head = 12, tail = 8): string {
  if (hash.length <= head + tail + 3) return hash;
  return `${hash.slice(0, head)}…${hash.slice(-tail)}`;
}
