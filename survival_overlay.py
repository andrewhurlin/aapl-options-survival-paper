"""Conservative budgeting overlay for paper simulations; not investment advice."""
from dataclasses import dataclass

@dataclass
class SurvivalStatus:
    monthly_burn: float
    liquid_reserve: float
    runway_months: float
    pressure: str
    max_position_risk: float

def assess_survival(monthly_burn, liquid_reserve, normal_position_risk=0.01):
    if monthly_burn <= 0 or liquid_reserve < 0:
        raise ValueError("monthly_burn must be positive and reserve non-negative")
    runway = liquid_reserve / monthly_burn
    if runway < 1:
        pressure, risk = "critical", 0.0
    elif runway < 3:
        pressure, risk = "high", normal_position_risk * 0.25
    elif runway < 6:
        pressure, risk = "moderate", normal_position_risk * 0.5
    else:
        pressure, risk = "stable", normal_position_risk
    return SurvivalStatus(monthly_burn, liquid_reserve, runway, pressure, risk)
