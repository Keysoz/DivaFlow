"""Governed select lists for the store UI.

Keeping the closed lists in the rules engine means the Ops page, the setup
wizard and the API validate against the same values instead of accepting
free text that later has to be guessed or cleaned up (DEC-185).
"""

from __future__ import annotations

# Major Egyptian cities for the setup wizard address select (stored value is
# the English city name used by ERPNext Address records).
EGYPT_CITIES: tuple[str, ...] = (
    "Cairo",
    "Alexandria",
    "Giza",
    "Shubra El Kheima",
    "Port Said",
    "Suez",
    "Luxor",
    "Mansoura",
    "El Mahalla El Kubra",
    "Tanta",
    "Asyut",
    "Ismailia",
    "Faiyum",
    "Zagazig",
    "Aswan",
    "Damietta",
    "Damanhur",
    "Minya",
    "Beni Suef",
    "Qena",
    "Sohag",
    "Hurghada",
    "Arish",
    "Banha",
    "Kafr El Sheikh",
    "Marsa Matruh",
    "Kharga",
)

# Expense categories stored in the Dukkan expense marker; the UI translates
# the label while the stored value stays stable.
EXPENSE_CATEGORIES: tuple[str, ...] = (
    "Rent",
    "Utilities",
    "Salaries",
    "Transport",
    "Maintenance",
    "Supplies",
    "Marketing",
    "Services",
    "Other",
)

# Standard reasons for a stock-count variance; a reason is mandatory when the
# counted quantity differs beyond the allowed variance.
COUNT_REASONS: tuple[str, ...] = (
    "Damaged",
    "Missing",
    "Counting error",
    "Stock adjustment",
    "Sample or gift",
    "Other",
)
