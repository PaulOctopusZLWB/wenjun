# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Product identity and noncommercial licensing metadata for WenJun (闻君)."""
from __future__ import annotations

PRODUCT_NAME = "闻君 (WenJun)"
PACKAGE_NAME = "wenjun"
VERSION = "0.1.0"
LICENSE_SPDX = "PolyForm-Noncommercial-1.0.0"
LICENSE_URL = "https://polyformproject.org/licenses/noncommercial/1.0.0"
REPO_URL = "https://github.com/PaulOctopusZLWB/wenjun"
COMMERCIAL_LICENSE_URL = f"{REPO_URL}/blob/main/COMMERCIAL_LICENSE.md"
COMMERCIAL_USE_ALLOWED = False
NONCOMMERCIAL_NOTICE = (
    "WenJun (闻君) is licensed under PolyForm-Noncommercial-1.0.0 "
    "(personal, academic, and non-profit use only). "
    "Commercial use, enterprise deployment, SaaS hosting, or OEM bundling requires a separate commercial license."
)


def license_summary() -> dict[str, object]:
    return {
        "product": PRODUCT_NAME,
        "version": VERSION,
        "license": LICENSE_SPDX,
        "license_url": LICENSE_URL,
        "commercial_use_allowed": COMMERCIAL_USE_ALLOWED,
        "commercial_license_url": COMMERCIAL_LICENSE_URL,
        "notice": NONCOMMERCIAL_NOTICE,
    }
