"""Approved Arabic names for operational ERPNext records (DEC-170).

The visible record names store staff pick in every form (Item Group, Supplier
Group, Customer Group, Territory, Price List, Warehouse, Mode of Payment) are
Arabic, like the rest of the Arabic-primary UI (docs/19). These are the actual
record names, shared by the Arabic and English interfaces, so they live here as
constants and both the governed scripts and the governed config use one list.

Historical English names are kept only in the legacy maps so resuming an older
store can rename or merge its records and so updated code can still find a
record before the migration has run. Structural records such as the Country
``Egypt``, the UOMs and the chart of accounts stay as they are.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

# Item groups ---------------------------------------------------------------
ITEM_GROUP = "عام"
DEFAULT_ITEM_GROUP = ITEM_GROUP

# Supplier groups -----------------------------------------------------------
SUPPLIER_GROUP_LOCAL = "محلي"
SUPPLIER_GROUP_IMPORT = "استيراد (الصين)"
SUPPLIER_GROUP_SHIPPING = "شحن وشحن سريع"
SUPPLIER_GROUP_PACKAGING = "تغليف"
SUPPLIER_GROUP_SERVICES = "خدمات"
SUPPLIER_GROUPS = (
    SUPPLIER_GROUP_LOCAL,
    SUPPLIER_GROUP_IMPORT,
    SUPPLIER_GROUP_SHIPPING,
    SUPPLIER_GROUP_PACKAGING,
    SUPPLIER_GROUP_SERVICES,
)

# Customer groups -----------------------------------------------------------
CUSTOMER_GROUP_INDIVIDUAL = "أفراد"
CUSTOMER_GROUP_COMMERCIAL = "تجاري"
CUSTOMER_GROUPS = (CUSTOMER_GROUP_INDIVIDUAL, CUSTOMER_GROUP_COMMERCIAL)

# Territory -----------------------------------------------------------------
TERRITORY = "مصر"

# Price lists ---------------------------------------------------------------
PRICE_LIST_BUYING = "شراء قياسي"
PRICE_LIST_SELLING = "بيع قياسي"
PRICE_LIST_WHOLESALE = "جملة"
DEFAULT_PRICE_LIST = PRICE_LIST_SELLING

# Warehouses (base names; ERPNext docnames append " - {abbr}") --------------
WAREHOUSE_STORES = "المخزن"
WAREHOUSE_SHOP = "المحل"
WAREHOUSE_GALLERY = "صالة العرض"
WAREHOUSE_RETURNS = "مرتجعات وتالف"
WAREHOUSE_IN_TRANSIT = "بضاعة بالطريق"
WAREHOUSE_SAMPLES = "عينات"

LEGACY_WAREHOUSE_BASES: Mapping[str, str] = {
    WAREHOUSE_STORES: "Stores",
    WAREHOUSE_SHOP: "Shop",
    WAREHOUSE_GALLERY: "Gallery",
    WAREHOUSE_RETURNS: "Returns and Defects",
    WAREHOUSE_IN_TRANSIT: "Goods In Transit",
    WAREHOUSE_SAMPLES: "Samples",
}

# Modes of payment ----------------------------------------------------------
MODE_OF_PAYMENT_CASH = "نقدي"
MODE_OF_PAYMENT_BANK_TRANSFER = "تحويل بنكي"
MODE_OF_PAYMENT_CARD = "بطاقة"
MODE_OF_PAYMENT_VODAFONE_CASH = "فودافون كاش"
MODE_OF_PAYMENT_INSTAPAY = "إنستاباي"
MODE_OF_PAYMENT_ECASH = "إي كاش"
MODE_OF_PAYMENT_WEPAY = "وي باي"
MODE_OF_PAYMENT_CHEQUE = "شيك"
MODE_OF_PAYMENT_CREDIT_CARD = "بطاقة ائتمان"
MODE_OF_PAYMENT_BANK_DRAFT = "حوالة مصرفية"
MODE_OF_PAYMENT_WIRE_TRANSFER = "تحويل سلكي"
DEFAULT_MODE_OF_PAYMENT = MODE_OF_PAYMENT_CASH

# Legacy English -> Arabic record names -------------------------------------
RECORD_RENAMES: Mapping[str, Mapping[str, str]] = {
    "Item Group": {"General": ITEM_GROUP},
    "Supplier Group": {
        "Local": SUPPLIER_GROUP_LOCAL,
        "Import (China)": SUPPLIER_GROUP_IMPORT,
        "Shipping/Courier": SUPPLIER_GROUP_SHIPPING,
        "Packaging": SUPPLIER_GROUP_PACKAGING,
        "Services": SUPPLIER_GROUP_SERVICES,
    },
    "Customer Group": {
        "Individual": CUSTOMER_GROUP_INDIVIDUAL,
        "Commercial": CUSTOMER_GROUP_COMMERCIAL,
    },
    "Territory": {"Egypt": TERRITORY},
    "Price List": {
        "Standard Buying": PRICE_LIST_BUYING,
        "Standard Selling": PRICE_LIST_SELLING,
        "Wholesale": PRICE_LIST_WHOLESALE,
    },
    "Warehouse": {legacy: arabic for arabic, legacy in LEGACY_WAREHOUSE_BASES.items()},
    "Mode of Payment": {
        "Cash": MODE_OF_PAYMENT_CASH,
        "Bank Transfer": MODE_OF_PAYMENT_BANK_TRANSFER,
        "Card": MODE_OF_PAYMENT_CARD,
        "Vodafone Cash": MODE_OF_PAYMENT_VODAFONE_CASH,
        "InstaPay": MODE_OF_PAYMENT_INSTAPAY,
        "ECash": MODE_OF_PAYMENT_ECASH,
        "WePay": MODE_OF_PAYMENT_WEPAY,
        "Cheque": MODE_OF_PAYMENT_CHEQUE,
        "Credit Card": MODE_OF_PAYMENT_CREDIT_CARD,
        "Bank Draft": MODE_OF_PAYMENT_BANK_DRAFT,
        "Wire Transfer": MODE_OF_PAYMENT_WIRE_TRANSFER,
    },
}

# Legacy workspace and dashboard block names (DEC-169 rebrand) --------------
LEGACY_WORKSPACES: Mapping[str, str] = {
    "Diva Store": "Dukkan",
    "Diva Reports": "Dukkan Reports",
    "Diva Guard": "Dukkan Guard",
    "Diva Analytics": "Dukkan Analytics",
}

LEGACY_CUSTOM_BLOCKS: Mapping[str, str] = {
    "DivaFlow Dashboard": "Dukkan Dashboard",
    "DivaFlow Analytics": "Dukkan Analytics",
}

# Legacy rebrand records (DEC-169): existing stores renamed their configuration
# records to the Dukkan names; a fresh store never has the old names.
LEGACY_REBRAND_RECORDS: Mapping[str, Mapping[str, str]] = {
    "Print Format": {"Diva Receipt 80mm": "Dukkan Receipt 80mm"},
    "POS Profile": {"Diva Counter": "Dukkan Counter"},
}

# Singles and Company defaults that name a renamed record -------------------
LEGACY_SINGLE_VALUES: tuple[tuple[str, str, str, str], ...] = (
    ("Stock Settings", "item_group", "General", ITEM_GROUP),
    ("Selling Settings", "selling_price_list", "Standard Selling", PRICE_LIST_SELLING),
    ("Buying Settings", "buying_price_list", "Standard Buying", PRICE_LIST_BUYING),
)

COMPANY_DEFAULT_WAREHOUSES = (
    "default_warehouse",
    "default_fg_warehouse",
    "default_wip_warehouse",
    "default_warehouse_for_sales_return",
    "default_scrap_warehouse",
)


def warehouse_docname(base: str, abbr: str) -> str:
    """ERPNext's Warehouse docname for a base name and company abbreviation."""
    return f"{base} - {abbr}" if abbr else base


def resolve_existing_name(existing: Iterable[str], preferred: str, legacy: str = "") -> str:
    """Prefer the Arabic name, fall back to its legacy English name if present."""
    names = {str(name) for name in existing}
    if preferred in names:
        return preferred
    if legacy and legacy in names:
        return legacy
    return preferred


def resolve_warehouse(
    existing: Iterable[str],
    base: str,
    *,
    legacy_base: str = "",
    abbr: str = "",
) -> str:
    """Find the warehouse docname for a base, preferring Arabic over legacy.

    With ``abbr`` the match is exact (``{base} - {abbr}``). Without it, a unique
    leaf whose docname starts with ``{base} - `` is accepted. When neither
    exists the Arabic name is returned (with the abbreviation when known) so
    callers report or target the configured name.
    """
    names = [str(name) for name in existing]
    candidates = [base]
    if legacy_base and legacy_base != base:
        candidates.append(legacy_base)
    for candidate in candidates:
        wanted = warehouse_docname(candidate, abbr) if abbr else candidate
        if wanted in names:
            return wanted
        if not abbr:
            prefix = candidate + " - "
            matches = sorted(name for name in names if name.startswith(prefix))
            if len(matches) == 1:
                return matches[0]
    return warehouse_docname(base, abbr) if abbr else base
