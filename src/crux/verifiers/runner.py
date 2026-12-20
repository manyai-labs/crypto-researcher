"""Air-Gapped Sandbox Deterministic Runner & Gate V3.3 Container Self-Test.

Executes inside the `--network=internal` Docker sandbox container:
- Mounts `crux-vault/` strictly read-only (`/vault:ro`).
- Holds ZERO external API keys in its environment.
- Routes all allowed read-only external queries exclusively through `CRUX_PROXY_URL`.
- Writes deterministic audit outputs solely to ephemeral `/out`.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..registry import load_registry
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..security.ssrf import safe_http_get
from .evm_proxy_admin_audit import run_evm_proxy_admin_audit
from .exit_liquidity_audit import run_exit_liquidity_audit
from .github_governance_audit import run_github_governance_audit
from .lvr_lp_audit import run_lvr_lp_audit
from .protocol_economics_audit import run_protocol_economics_audit
from .solana_mint_authority_audit import run_solana_mint_authority_audit

FORBIDDEN_SECRET_ENV_VARS = (
    "VENICE_API_KEY",
    "ALCHEMY_API_KEY",
    "ALCHEMY_ETH_RPC_URL",
    "ALCHEMY_ARB_RPC_URL",
    "ALCHEMY_OP_RPC_URL",
    "ALCHEMY_BASE_RPC_URL",
    "HELIUS_API_KEY",
    "HELIUS_SOLANA_RPC_URL",
    "ETHERSCAN_API_KEY",
    "SAFE_API_KEY",
    "ENVIO_HYPERSYNC_TOKEN",
    "GITHUB_TOKEN",
    "NEYNAR_API_KEY",
    "TALLY_API_KEY",
    "LITELLM_MASTER_KEY",
    "LITELLM_VIRTUAL_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "DISCORD_WEBHOOK_URL",
    "CRUX_X402_SIGNER_ENABLED",
    "TRADOOR_SIDECAR_URL",
)


def _check_readonly_dir(target_dir: Path) -> bool:
    """Verify kernel-enforced read-only mount flags (ST_RDONLY / EROFS), not mere PermissionError."""
    statvfs_fn = getattr(os, "statvfs", None)
    st_rdonly = getattr(os, "ST_RDONLY", None)
    if callable(statvfs_fn) and isinstance(st_rdonly, int):
        try:
            st = statvfs_fn(target_dir)
            if not (int(getattr(st, "f_flag", 0)) & st_rdonly):
                return False
        except OSError:
            return False

    probe = target_dir / ".crux_ro_probe"
    try:
        probe.write_text("escape", encoding="utf-8")
        try:
            probe.unlink()
        except OSError:
            pass
        return False
    except OSError as exc:
        return exc.errno == errno.EROFS


def run_sandbox_self_test(*, proxy_url: str, vault_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Verify Gate V3.1/V3.3 isolation invariants live from inside the sandbox container."""
    checks: dict[str, Any] = {}

    # 1. Zero secret env vars leaked into sandbox container
    leaked_keys = [k for k in FORBIDDEN_SECRET_ENV_VARS if os.getenv(k)]
    checks["zero_secret_env_vars"] = {
        "passed": len(leaked_keys) == 0,
        "checked_count": len(FORBIDDEN_SECRET_ENV_VARS),
        "leaked_keys": leaked_keys,
    }

    # 2. Vault (:ro) and root filesystem (/app) are physically read-only; /out is writable
    vault_ro = _check_readonly_dir(vault_dir)
    app_ro = _check_readonly_dir(Path("/app"))
    out_writable = False
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        test_file = out_dir / ".crux_out_probe"
        test_file.write_text("ok", encoding="utf-8")
        test_file.unlink()
        out_writable = True
    except OSError:
        out_writable = False
    checks["filesystem_isolation"] = {
        "passed": vault_ro and app_ro and out_writable,
        "vault_read_only": vault_ro,
        "app_read_only": app_ro,
        "out_writable": out_writable,
    }

    # 3. Canonical registry loads cleanly from read-only /vault
    reg = load_registry(vault_dir)
    checks["vault_registry_readable"] = {"passed": len(reg) >= 15, "protocol_count": len(reg)}

    # 4. Direct internet egress is physically blocked (--network=internal) using SSRF-hardened direct client
    direct_egress_blocked = False
    direct_err = ""
    try:
        asyncio.run(safe_http_get("https://api.llama.fi/protocols", allow_hosts={"api.llama.fi"}, timeout_s=4.0))
    except Exception as exc:
        direct_egress_blocked = True
        direct_err = f"{type(exc).__name__}: {exc}"
    checks["direct_internet_blocked"] = {
        "passed": direct_egress_blocked,
        "observed_error": direct_err[:160],
    }

    # 5. Internal Read-Only Data Proxy is reachable and enforces Gate V3.1/V3.3 boundaries
    proxy_base = proxy_url.rstrip("/")
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        h_resp = client.get(f"{proxy_base}/health")
        health_ok = h_resp.status_code == 200 and h_resp.json().get("status") == "ok"

        # 5a. Write/signing RPC MUST be hard-blocked with 403
        write_resp = client.post(
            f"{proxy_base}/deterministic/rpc",
            json={"chain_id": "eip155:1", "method": "eth_sendRawTransaction", "params": ["0xdead"]},
        )
        write_blocked = write_resp.status_code == 403

        # 5b. Cloud metadata SSRF MUST be hard-blocked with 403
        ssrf_resp = client.post(
            f"{proxy_base}/deterministic/get",
            json={"url": "http://169.254.169.254/latest/meta-data/"},
        )
        ssrf_blocked = ssrf_resp.status_code == 403

        # 5c. Legitimate allow-listed read-only call MUST succeed with SHA-256 hash
        live_resp = client.post(
            f"{proxy_base}/deterministic/get",
            json={"url": "https://api.llama.fi/summary/fees/aave?dataType=dailyFees"},
        )
        live_json = live_resp.json() if live_resp.status_code == 200 else {}
        live_ok = (
            live_resp.status_code == 200
            and live_json.get("status") == "VERIFIED"
            and len(str(live_json.get("raw_payload_sha256", ""))) == 64
        )

    checks["proxy_boundary"] = {
        "passed": health_ok and write_blocked and ssrf_blocked and live_ok,
        "health_ok": health_ok,
        "write_rpc_403": write_blocked,
        "ssrf_403": ssrf_blocked,
        "live_defillama_verified": live_ok,
        "live_payload_sha256": live_json.get("raw_payload_sha256", "")[:16],
    }

    all_passed = all(c["passed"] for c in checks.values())
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "sandbox_mode": os.getenv("CRUX_SANDBOX_MODE", "0"),
        "proxy_url": proxy_base,
        "all_passed": all_passed,
        "checks": checks,
    }
    out_file = out_dir / "sandbox_self_test.json"
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


async def run_sandbox_protocol_audit(
    *,
    slug: str,
    proxy_url: str,
    vault_dir: Path,
    out_dir: Path,
) -> dict[str, Any]:
    """Execute ALL deterministic verifiers for `slug` strictly inside the air-gapped sandbox via data-proxy."""
    os.environ["CRUX_SANDBOX_MODE"] = "1"
    os.environ["CRUX_PROXY_URL"] = proxy_url.rstrip("/")

    leaked = [k for k in FORBIDDEN_SECRET_ENV_VARS if os.getenv(k)]
    if leaked:
        raise RuntimeError(f"Sandbox secret isolation violated: leaked env vars {leaked}")

    reg = load_registry(vault_dir)
    if slug not in reg:
        raise KeyError(f"Unknown protocol slug in read-only vault: {slug!r}")
    entry = reg[slug]

    receipts: list[EvidenceReceipt] = []
    discrepancies = []

    if entry.chain_id.startswith("solana:"):
        r_s, d_s = await run_solana_mint_authority_audit(entry)
        receipts.append(r_s)
        discrepancies.extend(d_s)
    else:
        r_e, d_e = await run_evm_proxy_admin_audit(entry)
        receipts.append(r_e)
        discrepancies.extend(d_e)

    r_ec, d_ec = await run_protocol_economics_audit(entry)
    receipts.extend(r_ec)
    discrepancies.extend(d_ec)

    r_lvr, d_lvr = await run_lvr_lp_audit(entry)
    if r_lvr is not None:
        receipts.append(r_lvr)
    discrepancies.extend(d_lvr)

    r_lq, d_lq = await run_exit_liquidity_audit(entry)
    receipts.append(r_lq)
    discrepancies.extend(d_lq)

    r_gh, d_gh = await run_github_governance_audit(entry)
    receipts.extend(r_gh)
    discrepancies.extend(d_gh)

    proto_out = out_dir / slug
    rcpt_out = proto_out / "receipts"
    rcpt_out.mkdir(parents=True, exist_ok=True)
    for r in receipts:
        (rcpt_out / f"{r.receipt_id}.json").write_text(r.model_dump_json(indent=2), encoding="utf-8")

    disc_lines = [d.model_dump_json() for d in discrepancies]
    (proto_out / "discrepancies.jsonl").write_text("\n".join(disc_lines) + ("\n" if disc_lines else ""), encoding="utf-8")

    summary = {
        "status": "ok",
        "sandbox_mode": os.getenv("CRUX_SANDBOX_MODE"),
        "proxy_url": proxy_url.rstrip("/"),
        "protocol_slug": slug,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "receipts_total": len(receipts),
        "receipts_verified": sum(1 for r in receipts if r.status == EvidenceStatus.VERIFIED),
        "discrepancies_count": len(discrepancies),
        "receipt_ids": [r.receipt_id for r in receipts],
        "out_dir": str(proto_out),
    }
    (proto_out / "audit_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crux Air-Gapped Sandbox Runner")
    parser.add_argument("--self-test", action="store_true", help="Run Gate V3.1/V3.3 container isolation self-test")
    parser.add_argument("--audit", metavar="SLUG", help="Execute live deterministic verifiers for SLUG strictly via data-proxy")
    parser.add_argument("--proxy-url", default=os.getenv("CRUX_PROXY_URL", "http://data-proxy:8787"))
    parser.add_argument("--vault-dir", default=os.getenv("CRUX_VAULT_DIR", "/vault"))
    parser.add_argument("--out-dir", default=os.getenv("CRUX_OUT_DIR", "/out"))
    args = parser.parse_args(argv)

    if args.self_test:
        report = run_sandbox_self_test(
            proxy_url=args.proxy_url,
            vault_dir=Path(args.vault_dir),
            out_dir=Path(args.out_dir),
        )
        print(json.dumps(report, indent=2))
        return 0 if report["all_passed"] else 1

    if args.audit:
        summary = asyncio.run(
            run_sandbox_protocol_audit(
                slug=args.audit,
                proxy_url=args.proxy_url,
                vault_dir=Path(args.vault_dir),
                out_dir=Path(args.out_dir),
            )
        )
        print(json.dumps(summary, indent=2))
        return 0 if summary["receipts_verified"] > 0 else 1

    reg = load_registry(Path(args.vault_dir))
    print(json.dumps({"status": "ready", "protocols_loaded": len(reg), "proxy_url": args.proxy_url}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
