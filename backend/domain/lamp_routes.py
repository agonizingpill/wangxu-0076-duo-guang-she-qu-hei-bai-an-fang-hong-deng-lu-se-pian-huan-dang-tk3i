"""HTTP surface for sample withdrawal and red-lamp disable / relight workflow."""
from fastapi import APIRouter, Depends, Response

from core.access import allow
from core.db import transaction
from domain import lamp_control
from domain.contracts import (
    RoomRelightInput,
    RelightInput,
    TraceCheckInput,
    WithdrawalSubmission,
    WithdrawAliasInput,
    WithdrawInput,
)
from domain.photometric_evidence import list_references

router = APIRouter(tags=["撤样与红灯停用复亮"])


@router.get("/photometric-reference")
def references(paper_class: str | None = None, _actor=Depends(allow())):
    with transaction() as conn:
        return {"paper_class": paper_class, "references": list_references(conn, paper_class)}


@router.post("/sample-withdrawals", status_code=201)
def withdraw(body: WithdrawInput, response: Response, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        result = lamp_control.withdraw_sample(conn, body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.get("/sample-withdrawals")
def withdrawals(_actor=Depends(allow())):
    with transaction() as conn:
        return {"withdrawals": lamp_control.list_withdrawals(conn)}


@router.post("/photometric-reference/{sample_ref}/withdraw", status_code=201)
def withdraw_sample_alias(sample_ref: str, response: Response,
                          body: WithdrawAliasInput | None = None,
                          actor=Depends(allow("operator", "admin"))):
    form = WithdrawInput(
        sample_ref=sample_ref,
        reason=body.reason if body else "damp",
        detail=body.detail if body else None,
        idempotency_key=body.idempotency_key if body else None,
    )
    with transaction() as conn:
        result = lamp_control.withdraw_sample(conn, form, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/withdrawal-submissions", status_code=200)
def withdrawal_submission(body: WithdrawalSubmission, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return lamp_control.withdraw_with_action(conn, body, actor["username"])


@router.post("/sample-withdrawals/combined", status_code=200)
def withdrawal_combined(body: WithdrawalSubmission, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return lamp_control.withdraw_with_action(conn, body, actor["username"])


@router.get("/lamps/{room}")
def lamp(room: str, _actor=Depends(allow())):
    with transaction() as conn:
        return lamp_control.lamp_view(conn, room)


@router.get("/lamps")
def lamps(_actor=Depends(allow())):
    with transaction() as conn:
        return {"lamps": lamp_control.list_lamps(conn)}


@router.get("/lamp-disable-orders")
def disable_orders(_actor=Depends(allow())):
    with transaction() as conn:
        return {"orders": lamp_control.list_orders(conn)}


@router.post("/samples/{sample_ref}/withdraw", status_code=201)
def withdraw_sample_alias_v2(sample_ref: str, response: Response,
                             body: WithdrawAliasInput | None = None,
                             actor=Depends(allow("operator", "admin"))):
    form = WithdrawInput(
        sample_ref=sample_ref,
        reason=body.reason if body else "damp",
        detail=body.detail if body else None,
        idempotency_key=body.idempotency_key if body else None,
    )
    with transaction() as conn:
        result = lamp_control.withdraw_sample(conn, form, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/lamps/{room}/trace-check", status_code=200)
def lamp_trace_check(room: str, body: TraceCheckInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return lamp_control.trace_check_room(conn, room, body.trial, actor["username"])


@router.post("/lamps/{room}/verify", status_code=200)
def lamp_verify(room: str, _actor=Depends(allow())):
    with transaction() as conn:
        return lamp_control.verify_room(conn, room)


@router.post("/lamps/{room}/relight", status_code=201)
def lamp_relight(room: str, body: RoomRelightInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        if body.trial:
            trial_room = conn.execute(
                "SELECT room FROM filter_trials WHERE code=%s", (body.trial,),
            ).fetchone()
            if trial_room is None:
                from core.errors import DomainError
                raise DomainError(404, "Darkroom relighting trial not found")
            if trial_room["room"] != room:
                from core.errors import DomainError
                raise DomainError(409, "Relight trial does not belong to the lamp in the path")
            code = body.trial
        else:
            code = lamp_control.find_recheck_trial_for_order(conn, room, body)
        return lamp_control.relight(conn, code, body, actor["username"])


@router.post("/filter-trials/{code}/trace-check", status_code=200)
def trial_trace_check(code: str, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return lamp_control.trace_check_trial(conn, code, actor["username"])


@router.post("/filter-trials/{code}/relight", status_code=201)
def trial_relight(code: str, body: RelightInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return lamp_control.relight(conn, code, body, actor["username"])


@router.get("/lamp-disable-orders/{order_ref}")
def disable_order(order_ref: str, _actor=Depends(allow())):
    with transaction() as conn:
        return lamp_control.order_detail(conn, order_ref)
