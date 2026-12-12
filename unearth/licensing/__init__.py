"""Plans and pricing. Everything is free today (every price is 0).

Prices and which features each plan includes live in plans.json, so they can change
without touching recovery code. Optionally `remote_url` points at a hosted copy of the
same JSON, letting you update prices for all users without shipping a new version."""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field

PLANS_FILE = os.path.join(os.path.dirname(__file__), "plans.json")

FEATURES = {
    "scan_ntfs": "Scan NTFS volumes",
    "scan_fat": "Scan FAT12/16/32 volumes",
    "scan_exfat": "Scan exFAT volumes",
    "deep_scan": "Deep scan (file carving)",
    "partition_search": "Lost partition search",
    "recover": "Recover files (no size limit)",
    "imaging": "Disk imaging",
    "preview": "File preview",
    "reports": "CSV/JSON recovery reports",
}


@dataclass
class Plan:
    id: str
    name: str
    price: float
    billing: str
    description: str
    features: list[str] = field(default_factory=list)

    @property
    def price_label(self) -> str:
        return "Free" if not self.price else f"{self.price:g}"

    def allows(self, feature: str) -> bool:
        return "*" in self.features or feature in self.features


class PlanManager:
    def __init__(self, path: str = PLANS_FILE) -> None:
        self.path = path
        self.reload()

    def reload(self) -> None:
        with open(self.path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        url = cfg.get("remote_url")
        if url:
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 (admin-configured)
                    cfg = json.loads(resp.read().decode("utf-8"))
            except (OSError, ValueError):
                pass  # offline: keep the bundled plans
        self.currency = cfg.get("currency", "USD")
        self.plans = [Plan(p["id"], p["name"], float(p.get("price", 0)), p.get("billing", ""),
                           p.get("description", ""), list(p.get("features", ["*"])))
                      for p in cfg.get("plans", [])]
        active = cfg.get("active_plan")
        self.active = next((p for p in self.plans if p.id == active), None) or \
            (self.plans[0] if self.plans else Plan("community", "Community", 0, "forever", "", ["*"]))

    def allows(self, feature: str) -> bool:
        return self.active.allows(feature)

    def price_text(self, plan: Plan) -> str:
        return "Free" if not plan.price else f"{plan.price:,.2f} {self.currency}"


_manager: PlanManager | None = None


def plans() -> PlanManager:
    global _manager
    if _manager is None:
        _manager = PlanManager()
    return _manager
