"""Append-only SHA-256 hash-chained forecast & resolution ledger (Gate V4.3).

Every record chains `prev_hash` -> `entry_hash`. Modifying, deleting, or reordering any committed
prediction breaks `verify_chain()` immediately. Supports optional mirrored export (`CRUX_LEDGER_MIRROR_DIR`)
so an independent read-only copy + SHA-256 digest can be verified outside the agent workspace.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import threading
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..schemas.forecast import CruxForecastContract
from ..schemas.opportunity import OpportunitySetup

GENESIS_HASH = "0" * 64
_LEDGER_LOCKS_GUARD = threading.Lock()
_LEDGER_LOCKS: dict[Path, threading.RLock] = {}
_LEDGER_CACHE: dict[Path, dict[str, Any]] = {}


def _get_ledger_lock(path: Path) -> threading.RLock:
    resolved = path.resolve()
    with _LEDGER_LOCKS_GUARD:
        lock = _LEDGER_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _LEDGER_LOCKS[resolved] = lock
        return lock


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


@contextmanager
def _cross_process_ledger_lock(path: Path) -> Iterator[None]:
    """Serialize ledger reads/writes across both threads and OS processes via advisory file lock."""
    thread_lock = _get_ledger_lock(path)
    lock_file = path.with_name(path.name + ".lock")
    with thread_lock:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with lock_file.open("a+b") as lfh:
            if os.name == "nt":
                import msvcrt

                lfh.seek(0, os.SEEK_END)
                if lfh.tell() == 0:
                    lfh.write(b"\x00")
                    lfh.flush()
                acquired = False
                for _ in range(50):
                    try:
                        lfh.seek(0)
                        msvcrt.locking(lfh.fileno(), msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except OSError:
                        time.sleep(0.05)
                if not acquired:
                    lfh.seek(0)
                    msvcrt.locking(lfh.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    try:
                        lfh.seek(0)
                        msvcrt.locking(lfh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            else:
                import fcntl  # type: ignore[import-not-found]

                fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


class LedgerTamperError(RuntimeError):
    """Raised when hash-chain verification detects retroactive editing or deletion."""


class HashChainLedger:
    def __init__(self, ledger_path: Path | str, *, mirror_dir: Path | str | None = None) -> None:
        self.path = Path(ledger_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        env_mirror = os.getenv("CRUX_LEDGER_MIRROR_DIR", "").strip()
        self.mirror_dir: Path | None = Path(mirror_dir) if mirror_dir else (Path(env_mirror) if env_mirror else None)
        if self.mirror_dir is not None and self.mirror_dir.resolve() == self.path.parent.resolve():
            raise ValueError("CRUX_LEDGER_MIRROR_DIR must not resolve to the primary ledger directory")

    def _read_entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for idx, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise LedgerTamperError(f"Corrupted JSON at ledger line {idx}: {exc}") from exc
        return entries

    @staticmethod
    def _compute_entry_hash(prev_hash: str, record_type: str, committed_at_utc: str, payload: dict[str, Any]) -> str:
        canonical = json.dumps(
            {"prev_hash": prev_hash, "record_type": record_type, "committed_at_utc": committed_at_utc, "payload": payload},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _load_verified_entries_internal(self, *, force_full: bool = False) -> list[dict[str, Any]]:
        """Internal verified ledger load guarded by cross-process lock + SHA-256 content digest check."""
        resolved = self.path.resolve()
        if not self.path.exists():
            _LEDGER_CACHE.pop(resolved, None)
            return []
        st = self.path.stat()
        file_sha256 = _compute_file_sha256(self.path)
        cached = _LEDGER_CACHE.get(resolved)
        if (
            not force_full
            and cached is not None
            and cached["ino"] == st.st_ino
            and cached["size"] == st.st_size
            and cached["mtime_ns"] == st.st_mtime_ns
            and cached["file_sha256"] == file_sha256
        ):
            return cached["entries"]

        entries = self._read_entries()
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(entries, start=1):
            if entry.get("prev_hash") != expected_prev:
                _LEDGER_CACHE.pop(resolved, None)
                raise LedgerTamperError(f"Chain break at line {idx}: prev_hash mismatch")
            recomputed = self._compute_entry_hash(
                entry["prev_hash"],
                entry["record_type"],
                entry["committed_at_utc"],
                entry["payload"],
            )
            if entry.get("entry_hash") != recomputed:
                _LEDGER_CACHE.pop(resolved, None)
                raise LedgerTamperError(f"Tamper detected at line {idx}: entry_hash mismatch")
            expected_prev = recomputed
        _LEDGER_CACHE[resolved] = {
            "ino": st.st_ino,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "file_sha256": file_sha256,
            "tail_hash": expected_prev,
            "entries": entries,
        }
        return entries

    def _load_verified_entries_cached(self, *, force_full: bool = False) -> list[dict[str, Any]]:
        """Return isolated deep copies of SHA-256 verified ledger entries so callers cannot mutate cache."""
        with _cross_process_ledger_lock(self.path):
            return copy.deepcopy(self._load_verified_entries_internal(force_full=force_full))

    def verify_chain(self, *, full: bool = True) -> int:
        """Verify hash-chain integrity; `full=True` re-hashes every entry, `full=False` verifies content SHA-256."""
        with _cross_process_ledger_lock(self.path):
            return len(self._load_verified_entries_internal(force_full=full))

    def _sync_mirror(self) -> None:
        """Atomically mirror ledger.jsonl + SHA-256 digest when CRUX_LEDGER_MIRROR_DIR is configured."""
        if self.mirror_dir is None or not self.path.exists():
            return
        if self.mirror_dir.resolve() == self.path.parent.resolve():
            raise ValueError("CRUX_LEDGER_MIRROR_DIR must not resolve to the primary ledger directory")
        self.mirror_dir.mkdir(parents=True, exist_ok=True)
        dest = self.mirror_dir / self.path.name
        tmp = dest.with_suffix(".jsonl.tmp")
        shutil.copyfile(self.path, tmp)
        digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
        tmp.replace(dest)
        sha_dest = self.mirror_dir / f"{self.path.stem}.sha256"
        sha_tmp = sha_dest.with_suffix(".sha256.tmp")
        sha_tmp.write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
        sha_tmp.replace(sha_dest)

    def _append(self, record_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        resolved = self.path.resolve()
        payload_copy = copy.deepcopy(payload)
        with _cross_process_ledger_lock(self.path):
            entries = self._load_verified_entries_internal(force_full=False)
            prev_hash = entries[-1]["entry_hash"] if entries else GENESIS_HASH
            committed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entry_hash = self._compute_entry_hash(prev_hash, record_type, committed_at, payload_copy)
            record = {
                "seq": len(entries) + 1,
                "prev_hash": prev_hash,
                "record_type": record_type,
                "committed_at_utc": committed_at,
                "payload": payload_copy,
                "entry_hash": entry_hash,
            }
            line_bytes = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
            with self.path.open("ab") as fh:
                pre_size = os.fstat(fh.fileno()).st_size
                fh.write(line_bytes)
                fh.flush()
                os.fsync(fh.fileno())
                st = os.fstat(fh.fileno())
            if st.st_size == pre_size + len(line_bytes):
                entries.append(record)
                _LEDGER_CACHE[resolved] = {
                    "ino": st.st_ino,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "file_sha256": _compute_file_sha256(self.path),
                    "tail_hash": entry_hash,
                    "entries": entries,
                }
            else:
                # Concurrent external writer altered file size; force clean reload & verification
                _LEDGER_CACHE.pop(resolved, None)
                self._load_verified_entries_internal(force_full=True)
            try:
                self._sync_mirror()
            except ValueError:
                raise
            except Exception as exc:
                # Primary append already committed cleanly; surface mirror drift via warning instead of silent pass
                warnings.warn(f"Ledger mirror sync failed ({self.mirror_dir}): {type(exc).__name__}: {exc}", stacklevel=2)
            return copy.deepcopy(record)

    def commit_contract(self, contract: CruxForecastContract) -> dict[str, Any]:
        payload = json.loads(contract.model_dump_json())
        payload["contract_commit_sha256"] = contract.compute_commit_sha256()
        return self._append("FORECAST_COMMIT", payload)

    def _append_if_absent(
        self,
        record_type: str,
        payload: dict[str, Any],
        *,
        duplicate_predicate: Any | None = None,
    ) -> dict[str, Any]:
        """Atomically append under cross-process lock, returning existing matching record if already committed."""
        resolved = self.path.resolve()
        payload_copy = copy.deepcopy(payload)
        with _cross_process_ledger_lock(self.path):
            entries = self._load_verified_entries_internal(force_full=False)
            if duplicate_predicate is not None:
                for existing in entries:
                    if existing.get("record_type") == record_type and duplicate_predicate(existing.get("payload") or {}):
                        return copy.deepcopy(existing)
            prev_hash = entries[-1]["entry_hash"] if entries else GENESIS_HASH
            committed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entry_hash = self._compute_entry_hash(prev_hash, record_type, committed_at, payload_copy)
            record = {
                "seq": len(entries) + 1,
                "prev_hash": prev_hash,
                "record_type": record_type,
                "committed_at_utc": committed_at,
                "payload": payload_copy,
                "entry_hash": entry_hash,
            }
            line_bytes = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
            with self.path.open("ab") as fh:
                pre_size = os.fstat(fh.fileno()).st_size
                fh.write(line_bytes)
                fh.flush()
                os.fsync(fh.fileno())
                st = os.fstat(fh.fileno())
            if st.st_size == pre_size + len(line_bytes):
                entries.append(record)
                _LEDGER_CACHE[resolved] = {
                    "ino": st.st_ino,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "file_sha256": _compute_file_sha256(self.path),
                    "tail_hash": entry_hash,
                    "entries": entries,
                }
            else:
                _LEDGER_CACHE.pop(resolved, None)
                self._load_verified_entries_internal(force_full=True)
            try:
                self._sync_mirror()
            except ValueError:
                raise
            except Exception as exc:
                warnings.warn(f"Ledger mirror sync failed ({self.mirror_dir}): {type(exc).__name__}: {exc}", stacklevel=2)
            return copy.deepcopy(record)

    def commit_resolution(
        self,
        *,
        contract_id: str,
        pred_id: str,
        outcome: int,
        evidence_receipt_id: str,
    ) -> dict[str, Any]:
        if isinstance(outcome, bool) or outcome not in (0, 1):
            raise ValueError(f"Unconditional Brier resolution requires outcome in {{0, 1}}, got {outcome}")
        return self._append_if_absent(
            "PREDICTION_RESOLUTION",
            {
                "contract_id": contract_id,
                "pred_id": pred_id,
                "outcome": outcome,
                "evidence_receipt_id": evidence_receipt_id,
            },
            duplicate_predicate=lambda p: p.get("contract_id") == contract_id and p.get("pred_id") == pred_id,
        )

    def list_commits_and_resolutions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        entries = self._load_verified_entries_cached(force_full=False)
        commits = [e["payload"] for e in entries if e["record_type"] == "FORECAST_COMMIT"]
        resolutions = [e["payload"] for e in entries if e["record_type"] == "PREDICTION_RESOLUTION"]
        return commits, resolutions

    def commit_opportunity_setup(self, setup: OpportunitySetup) -> dict[str, Any]:
        """Auto-lock a Score >= 70 OpportunitySetup into the SHA-256 tamper-proof ledger (Gate V4.3)."""
        payload = json.loads(setup.model_dump_json())
        return self._append("OPPORTUNITY_COMMIT", payload)

    def commit_opportunity_resolution(
        self,
        *,
        setup_id: str,
        primary_engine: str,
        asset_symbol: str,
        direction: str,
        horizon: str,
        entry_price_usd: str,
        exit_price_usd: str,
        btc_entry_price_usd: str,
        btc_exit_price_usd: str,
        raw_return_pct: str,
        excess_vs_btc_pct: str,
        outcome: int,
        evidence_receipt_id: str,
        exec_return_pct: str | None = None,
        exec_outcome: int | None = None,
        exit_reason: str | None = None,
        fee_bps: str | None = None,
        funding_pct: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(outcome, bool) or outcome not in (0, 1):
            raise ValueError(f"Opportunity resolution requires outcome in {{0, 1}}, got {outcome}")
        if exec_outcome is not None and (isinstance(exec_outcome, bool) or exec_outcome not in (0, 1)):
            raise ValueError(f"Opportunity resolution requires exec_outcome in {{0, 1}}, got {exec_outcome}")
        payload: dict[str, Any] = {
            "setup_id": setup_id,
            "primary_engine": primary_engine,
            "asset_symbol": asset_symbol,
            "direction": direction,
            "horizon": horizon,
            "entry_price_usd": entry_price_usd,
            "exit_price_usd": exit_price_usd,
            "btc_entry_price_usd": btc_entry_price_usd,
            "btc_exit_price_usd": btc_exit_price_usd,
            "raw_return_pct": raw_return_pct,
            "excess_vs_btc_pct": excess_vs_btc_pct,
            "outcome": outcome,
            "evidence_receipt_id": evidence_receipt_id,
        }
        if exec_return_pct is not None:
            payload["exec_return_pct"] = exec_return_pct
        if exec_outcome is not None:
            payload["exec_outcome"] = int(exec_outcome)
        if exit_reason is not None:
            payload["exit_reason"] = exit_reason
        if fee_bps is not None:
            payload["fee_bps"] = fee_bps
        if funding_pct is not None:
            payload["funding_pct"] = funding_pct
        return self._append_if_absent(
            "OPPORTUNITY_RESOLUTION",
            payload,
            duplicate_predicate=lambda p: p.get("setup_id") == setup_id,
        )

    def list_opportunity_commits_and_resolutions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        entries = self._load_verified_entries_cached(force_full=False)
        commits = [e["payload"] for e in entries if e["record_type"] == "OPPORTUNITY_COMMIT"]
        resolutions = [e["payload"] for e in entries if e["record_type"] == "OPPORTUNITY_RESOLUTION"]
        return commits, resolutions
