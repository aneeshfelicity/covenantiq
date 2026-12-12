"""Idempotent seed: python -m pipelines.seed"""
from __future__ import annotations

from pipelines.medallion_runner import read_table, run_all


def main() -> None:
    out = run_all()
    print(f"\nCovenantIQ seed complete in {out['seconds']}s | embeddings: {out['index']['embedding_backend']} "
          f"| chunks: {out['index']['chunk_count']} | qdrant persisted: {out['index']['qdrant_persisted']}")
    print(f"\n{'Borrower':<9}{'Name':<34}{'NetLev':>7}{'IntCov':>7}{'Liq':>8}{'DSCR':>6}  Status")
    for r in sorted(read_table("gold", "gold_borrower_covenant_status"), key=lambda r: r["borrower_id"]):
        print(f"{r['borrower_id']:<9}{r['legal_name'][:32]:<34}{r['net_leverage']:>7.2f}{r['interest_coverage']:>7.2f}"
              f"{r['liquidity']:>8.1f}{r['dscr']:>6.2f}  {r['status']}")
    print("\nDelta table versions:")
    for layer in ("bronze", "silver", "gold"):
        print(f"  {layer}: " + ", ".join(f"{k}=v{v}" for k, v in out[layer].items()))
    chunks = read_table("silver", "silver_document_chunks")
    print(f"\nPII redactions: {sum(c['pii_redactions'] for c in chunks)} | "
          f"injection-flagged chunks: {sum(1 for c in chunks if c['injection_flagged'])}")


if __name__ == "__main__":
    main()
