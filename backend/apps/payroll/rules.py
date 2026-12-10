from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

ZERO = Decimal(0)
ONE = Decimal(1)


def _number(value, label, minimum=None, maximum=None):
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{label} must be a number.")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValidationError(f"{label} must be a number.")
    if not number.is_finite():  # "NaN" and "Infinity" parse, then break every comparison
        raise ValidationError(f"{label} must be a finite number.")
    if minimum is not None and number < minimum:
        raise ValidationError(f"{label} must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise ValidationError(f"{label} must be at most {maximum}.")
    return number


def _text(number):
    return format(number, "f")  # exact text, never scientific notation


def _exact_keys(raw, expected, label):
    if not isinstance(raw, dict):
        raise ValidationError(f"{label} must be an object.")
    unknown, missing = set(raw) - expected, expected - set(raw)
    if unknown:
        raise ValidationError(
            f"{label}: unknown setting(s): {', '.join(sorted(map(str, unknown)))}.")
    if missing:
        raise ValidationError(
            f"{label}: missing setting(s): {', '.join(sorted(missing))}.")


def normalise_overtime(raw):
    _exact_keys(raw, {"monthly_hours_divisor", "bands"}, "Overtime rules")
    divisor = _number(raw["monthly_hours_divisor"],
                      "The monthly hours divisor", ONE, Decimal(744))
    bands = raw["bands"]
    if not isinstance(bands, list) or len(bands) > 5:
        raise ValidationError(
            "Overtime bands must be a list of at most 5 bands.")
    cleaned, previous = [], None
    for band in bands:
        _exact_keys(band, {"after_hours", "multiplier"}, "An overtime band")
        after = _number(band["after_hours"],
                        "'after_hours'", ZERO, Decimal(24))
        if after * 60 != (after * 60).to_integral_value():
            raise ValidationError(
                "'after_hours' must be a whole number of minutes (for example 8 or 8.25).")
        multiplier = _number(band["multiplier"],
                             "'multiplier'", ONE, Decimal(5))
        if previous is not None and after <= previous:
            raise ValidationError(
                "Overtime bands must start at increasing hours.")
        previous = after
        cleaned.append({"after_hours": _text(after),
                       "multiplier": _text(multiplier)})
    return {"monthly_hours_divisor": _text(divisor), "bands": cleaned}


def normalise_income_tax(raw):
    _exact_keys(raw, {"brackets", "pension_deductible"}, "Income tax rules")
    if not isinstance(raw["pension_deductible"], bool):
        raise ValidationError("'pension_deductible' must be true or false.")
    brackets = raw["brackets"]
    if not isinstance(brackets, list) or not 1 <= len(brackets) <= 12:
        raise ValidationError("Provide between 1 and 12 tax brackets.")
    cleaned, previous = [], None
    for index, bracket in enumerate(brackets):
        _exact_keys(bracket, {"up_to", "rate"}, "A tax bracket")
        if index == len(brackets) - 1:
            if bracket["up_to"] is not None:
                raise ValidationError(
                    "The last bracket must have 'up_to' set to null (no upper limit).")
            limit = None
        else:
            limit = _number(bracket["up_to"], "'up_to'", Decimal("0.01"))
            if previous is not None and limit <= previous:
                raise ValidationError("Bracket limits must increase.")
            previous = limit
        rate = _number(bracket["rate"], "'rate'", ZERO, Decimal("0.6"))
        cleaned.append(
            {"up_to": None if limit is None else _text(limit), "rate": _text(rate)})
    return {"brackets": cleaned, "pension_deductible": raw["pension_deductible"]}


def normalise_pension(raw):
    _exact_keys(raw, {"employee_rate", "employer_rate",
                "base"}, "Pension rules")
    if raw["base"] not in ("base_pay", "gross"):
        raise ValidationError("'base' must be 'base_pay' or 'gross'.")
    return {
        "employee_rate": _text(_number(raw["employee_rate"], "'employee_rate'", ZERO, Decimal("0.5"))),
        "employer_rate": _text(_number(raw["employer_rate"], "'employer_rate'", ZERO, Decimal("0.5"))),
        "base": raw["base"],
    }


NORMALISERS = {
    "overtime": normalise_overtime, "income_tax": normalise_income_tax, "pension": normalise_pension,
}


def normalise_rules(kind, raw):
    """Validate a rule set and return it in canonical form (numbers as exact text)."""
    return NORMALISERS[kind](raw)


# ---------- the arithmetic ----------

def split_overtime(minutes, bands):
    """How many of one day's minutes fall into each overtime band.
    `bands` is [(threshold_in_minutes, multiplier), ...], ascending."""
    parts = []
    for index, (threshold, multiplier) in enumerate(bands):
        upper = bands[index + 1][0] if index + 1 < len(bands) else None
        top = Decimal(minutes) if upper is None else min(
            Decimal(minutes), upper)
        inside = top - threshold
        if inside > 0:
            parts.append((inside, multiplier))
    return parts


def income_tax(taxable, brackets):
    """Marginal tax: each bracket taxes only the slice of income that falls inside it."""
    tax, lower = ZERO, ZERO
    for bracket in brackets:
        upper = None if bracket["up_to"] is None else Decimal(bracket["up_to"])
        top = taxable if upper is None else min(taxable, upper)
        if top > lower:
            tax += (top - lower) * Decimal(bracket["rate"])
        if upper is None or taxable <= upper:
            break
        lower = upper
    return tax
