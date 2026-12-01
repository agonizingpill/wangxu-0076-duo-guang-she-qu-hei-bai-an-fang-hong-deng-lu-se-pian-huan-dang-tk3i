"""Inputs for darkroom fit, measured channels and exposed paper pairs."""
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel,ConfigDict,Field,model_validator

Code = Annotated[str, Field(min_length=2,max_length=45,pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]+$")]
Signal = Annotated[float,Field(ge=0,le=100,multiple_of=.0001)]


class PaperClass(StrEnum):
    GRADED = "graded_fb"
    VARIABLE = "vc_rc"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)


class FlexInput(BaseModel):
    """Newer workflow inputs tolerate harmless extra/alias fields from callers."""
    model_config = ConfigDict(extra="ignore",allow_inf_nan=False)


class TrialInput(Input):
    code: Code
    room: Code
    current_serial: Code
    candidate_serial: Code
    paper_batch: Code


class RecheckTrialInput(TrialInput):
    """A relight recheck keeps the installed filter in frame (equal serials)."""
    purpose: Literal["changeover", "recheck"] = "changeover"
    disable_ref: Code | None = None


class Signals(Input):
    blue: Signal
    green: Signal
    red: Signal
    minutes: float = Field(gt=0,le=45,multiple_of=.01)


class CalibrateInput(Signals):
    sample_ref: Code
    paper_class: PaperClass
    measured_fog: float = Field(ge=0,le=1)


class PhotometerInput(Signals):
    meter_ref: Code


class CouponInput(Input):
    meter_run: int = Field(gt=0)
    paper_batch: Code
    control_ref: Code
    exposed_ref: Code
    control_density: float = Field(ge=0,le=3,multiple_of=.0001)
    exposed_density: float = Field(ge=0,le=3,multiple_of=.0001)


class ReleaseInput(Input):
    job_id: int = Field(gt=0)
    exposure: int = Field(gt=0)
    fitted_serial: Code
    seating_ref: Code


class WithdrawInput(FlexInput):
    sample_ref: Code
    reason: str = Field(default="damp", min_length=1, max_length=60)
    detail: str | None = Field(default=None, max_length=300)
    idempotency_key: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_common_aliases(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("sample_ref") and data.get("sample"):
                data["sample_ref"] = data["sample"]
            if not data.get("idempotency_key"):
                for alias in ("idempotencyKey", "request_key", "key"):
                    if data.get(alias):
                        data["idempotency_key"] = data[alias]
                        break
            data.pop("sample", None)
        return data


class WithdrawAliasInput(FlexInput):
    """Body for the path-scoped withdrawal alias; sample_ref comes from the path."""
    reason: str = Field(default="damp", min_length=1, max_length=60)
    detail: str | None = Field(default=None, max_length=300)
    idempotency_key: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_key_alias(cls, data):
        if isinstance(data, dict) and not data.get("idempotency_key"):
            for alias in ("idempotencyKey", "request_key", "key"):
                if data.get(alias):
                    data = {**data, "idempotency_key": data[alias]}
                    break
        return data


class TraceCheckInput(FlexInput):
    trial: Code | None = None
    code: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _alias_code(cls, data):
        if isinstance(data, dict) and not data.get("trial") and data.get("code"):
            data = {**data, "trial": data["code"]}
        return data


class RelightInput(FlexInput):
    job_id: int = Field(gt=0)
    exposure: int = Field(gt=0)
    fitted_serial: Code
    seating_ref: Code
    disable_ref: Code | None = None
    disable_order_id: int | None = Field(default=None, gt=0)
    # Common alternative credential field names.
    order_ref: Code | None = None
    order_id: int | None = Field(default=None, gt=0)

    def resolved_order_ref(self) -> str | None:
        return self.disable_ref or self.order_ref

    def resolved_order_id(self) -> int | None:
        return self.disable_order_id or self.order_id


class RoomRelightInput(RelightInput):
    trial: Code | None = None
    trial_code: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _alias_trial(cls, data):
        if isinstance(data, dict) and not data.get("trial") and data.get("trial_code"):
            data = {**data, "trial": data["trial_code"]}
        return data


class CombinedAction(FlexInput):
    """A withdrawal submitted together with a shift acceptance or a relight."""
    kind: Literal["replacement", "relight"]
    trial: Code
    job_id: int = Field(gt=0)
    exposure: int = Field(gt=0)
    fitted_serial: Code
    seating_ref: Code
    disable_ref: Code | None = None
    disable_order_id: int | None = Field(default=None, gt=0)
    order_ref: Code | None = None
    order_id: int | None = Field(default=None, gt=0)


class WithdrawalSubmission(WithdrawInput):
    action: CombinedAction | None = None
