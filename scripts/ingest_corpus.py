"""从核验清单批量入库政策、通知与预置流程清单。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.services.ingestion.ingestor import ingest_corpus  # noqa: E402
from app.services.ingestion.manifest_io import ManifestError  # noqa: E402

DEFAULT_POLICY_MANIFEST = PROJECT_ROOT / "data" / "manifests" / "policies_manifest.json"
DEFAULT_NOTICE_MANIFEST = PROJECT_ROOT / "data" / "manifests" / "notices_manifest.json"


async def _run(policies: Path | None, notices: Path | None) -> int:
    async with AsyncSessionLocal() as session:
        try:
            stats = await ingest_corpus(
                session,
                policies_manifest=policies,
                notices_manifest=notices,
                project_root=PROJECT_ROOT,
            )
            await session.commit()
        except ManifestError as exc:
            await session.rollback()
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await session.rollback()
            print(f"入库异常：{exc}", file=sys.stderr)
            return 1
    print(stats.render_report())
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 2 政策与通知离线批量入库")
    parser.add_argument("--policies", type=Path, help="政策核验清单 JSON/CSV")
    parser.add_argument("--notices", type=Path, help="通知核验清单 JSON")
    args = parser.parse_args()

    policies = args.policies
    notices = args.notices
    if policies is None and notices is None:
        policies = DEFAULT_POLICY_MANIFEST if DEFAULT_POLICY_MANIFEST.exists() else None
        notices = DEFAULT_NOTICE_MANIFEST if DEFAULT_NOTICE_MANIFEST.exists() else None
    if policies is None and notices is None:
        print(
            "未找到核验清单，请先运行 crawl_policies.py / crawl_notices.py，"
            "或显式传入 --policies/--notices",
            file=sys.stderr,
        )
        raise SystemExit(1)
    if policies is not None and not policies.exists():
        print(f"政策清单不存在：{policies}", file=sys.stderr)
        raise SystemExit(1)
    if notices is not None and not notices.exists():
        print(f"通知清单不存在：{notices}", file=sys.stderr)
        raise SystemExit(1)

    raise SystemExit(asyncio.run(_run(policies, notices)))


if __name__ == "__main__":
    main()
