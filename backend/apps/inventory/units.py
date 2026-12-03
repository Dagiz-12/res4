from decimal import Decimal

from django.core.exceptions import ValidationError

# unit -> (family, multiplier to the family's base unit)
UNITS = {
    "g": ("mass", Decimal(1)),
    "kg": ("mass", Decimal(1000)),
    "ml": ("volume", Decimal(1)),
    "l": ("volume", Decimal(1000)),
    "pcs": ("count", Decimal(1)),
}


def factor(unit, base_unit):
    """How many base units are in one `unit`. Raises if the families differ."""
    if unit not in UNITS or base_unit not in UNITS:
        raise ValidationError(f"Unknown unit: {unit!r}.")
    family, multiplier = UNITS[unit]
    base_family, base_multiplier = UNITS[base_unit]
    if family != base_family:
        raise ValidationError(f"Cannot convert {unit} to {base_unit}.")
    return multiplier / base_multiplier
