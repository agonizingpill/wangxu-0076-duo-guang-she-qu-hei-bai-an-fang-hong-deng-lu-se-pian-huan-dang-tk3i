"""Calibration-sample withdrawal, red-lamp deactivation orders and relight credentials.

Rules (任务增补):
* 受潮校准纸样必须撤样；预测只使用未撤样的同纸类历史。
* 在用红灯若靠引用了撤样的验收通过，即开停用单；滤片留在框内、原换档签单留存。
* 同纸类签单无法查清所用纸样时，同样先停用。
* 停用灯按原相纸批次重做预测 + 独立纸条复验，合格才复亮并留凭据。
* 撤样与签字/复亮并发时，以房间级咨询锁串行化：撤样先定则旧预测退回；
  签字先成则撤样的对账仍会补开停用单。
* 同一撤样重试幂等，不重复开停用单；查灯接口可核对停用与复亮凭据。
"""
from decimal import Decimal
from uuid import uuid4

from core.errors import DomainError
from domain.exposure_trials import editable, read as read_trial
from domain.filter_calibration import room_advisory_lock
from domain.installation import room as room_row
from domain.photometric_evidence import (
    all_references,
    latest_exposure,
    latest_meter,
    references,
)
from domain.principal_response import fingerprint

REASON_ALIASES = {
    "damp": "damp", "moisture": "damp", "wet": "damp", "humid": "damp",
    "受潮": "damp", "潮湿": "damp", "受潮了": "damp",
    "damaged": "damaged", "damage": "damaged", "损坏": "damaged",
    "unclear": "unclear", "unknown": "unclear", "查不清": "unclear", "不清": "unclear",
}
DENSITY_MIN = Decimal("-0.010")
DENSITY_MAX = Decimal("0.050")


def new_ref(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:12].upper()}"


def normalize_reason(raw: str | None) -> str:
    key = (raw or "damp").strip().lower()
    return REASON_ALIASES.get(key, "damp")


# ---------------------------------------------------------------------------
# Prediction lineage
# ---------------------------------------------------------------------------

def job_uses_sample(conn, job: dict, sample_ref: str) -> bool:
    """True when a model job's training set contained the given sample."""
    result = job.get("result")
    if isinstance(result, dict):
        refs = result.get("sample_refs")
        if isinstance(refs, list) and refs:
            return sample_ref in refs
        # Legacy jobs recorded only a fingerprint over the full same-class set;
        # reference rows are retained (withdrawal is a marker), so compare it.
        payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
        trial_code = payload.get("trial")
        if trial_code and result.get("training_sha256"):
            trial = conn.execute(
                "SELECT paper_class FROM filter_trials WHERE code=%s", (trial_code,),
            ).fetchone()
            if trial and result["training_sha256"] == fingerprint(
                all_references(conn, trial["paper_class"])
            ):
                return True
    return False


def return_jobs_for_sample(conn, withdrawal: dict, sample_ref: str) -> list[dict]:
    """Record every old prediction that referenced the withdrawn sample."""
    jobs = conn.execute(
        "SELECT id, kind, payload, result FROM jobs WHERE kind='model_darkroom_fog' ORDER BY id",
    ).fetchall()
    returned = []
    for job in jobs:
        if not job_uses_sample(conn, job, sample_ref):
            continue
        row = conn.execute(
            """
            INSERT INTO prediction_returns(job_id, withdrawal_id, sample_ref, reason)
            VALUES (%s, %s, %s, 'withdrawn_calibration_sample')
            ON CONFLICT (job_id, withdrawal_id) DO NOTHING
            RETURNING id, job_id, withdrawal_id, sample_ref, created_at
            """,
            (job["id"], withdrawal["id"], sample_ref),
        ).fetchone()
        if row is not None:
            returned.append(row)
    return returned


def job_is_returned(conn, job_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM prediction_returns WHERE job_id=%s LIMIT 1", (job_id,),
    ).fetchone() is not None


# ---------------------------------------------------------------------------
# Disable orders and lamp state
# ---------------------------------------------------------------------------

def _create_disable_order(conn, *, room_code: str, reason: str, actor: str,
                          withdrawal_id: int | None = None,
                          release_trial: str | None = None,
                          paper_batch: str | None = None) -> dict:
    if reason == "withdrawn_sample":
        existing = conn.execute(
            "SELECT * FROM lamp_disable_orders WHERE source_withdrawal=%s AND room=%s FOR UPDATE",
            (withdrawal_id, room_code),
        ).fetchone()
    else:
        existing = conn.execute(
            "SELECT * FROM lamp_disable_orders "
            "WHERE reason='untraceable_signoff' AND source_release=%s FOR UPDATE",
            (release_trial,),
        ).fetchone()
    if existing is not None:
        return existing
    return conn.execute(
        """
        INSERT INTO lamp_disable_orders
            (order_ref, room, reason, source_withdrawal, source_release, paper_batch, opened_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (new_ref("LDO"), room_code, reason, withdrawal_id, release_trial, paper_batch, actor),
    ).fetchone()


def _mark_lamp_disabled(conn, room_code: str, order_id: int) -> None:
    conn.execute(
        """
        INSERT INTO lamp_states(room, status, active_order_id, updated_at)
        VALUES (%s, 'disabled', %s, now())
        ON CONFLICT (room) DO UPDATE
            SET status='disabled', active_order_id=EXCLUDED.active_order_id, updated_at=now()
        """,
        (room_code, order_id),
    )


def recompute_lamp_state(conn, room_code: str) -> dict:
    open_order = conn.execute(
        "SELECT id FROM lamp_disable_orders WHERE room=%s AND status='open' ORDER BY id LIMIT 1",
        (room_code,),
    ).fetchone()
    if open_order is not None:
        conn.execute(
            """
            INSERT INTO lamp_states(room, status, active_order_id, updated_at)
            VALUES (%s, 'disabled', %s, now())
            ON CONFLICT (room) DO UPDATE
                SET status='disabled', active_order_id=EXCLUDED.active_order_id, updated_at=now()
            """,
            (room_code, open_order["id"]),
        )
        return {"status": "disabled", "active_order_id": open_order["id"]}
    conn.execute(
        """
        INSERT INTO lamp_states(room, status, active_order_id, updated_at)
        VALUES (%s, 'lit', NULL, now())
        ON CONFLICT (room) DO UPDATE SET status='lit', active_order_id=NULL, updated_at=now()
        """,
        (room_code,),
    )
    return {"status": "lit", "active_order_id": None}


def _current_release(conn, room_code: str, installed_serial: str) -> dict | None:
    """The retained shift sign-off that accepted the filter currently in frame."""
    return conn.execute(
        """
        SELECT rl.*, t.code AS trial_code, t.paper_batch AS paper_batch
        FROM filter_releases rl
        JOIN filter_trials t ON t.code = rl.trial
        WHERE t.room=%s AND t.candidate_serial=%s
        ORDER BY rl.signed_at DESC, rl.trial DESC
        LIMIT 1
        """,
        (room_code, installed_serial),
    ).fetchone()


def reconcile_withdrawal_rooms(conn, withdrawal: dict, sample_ref: str, actor: str) -> list[dict]:
    """Disable every in-use lamp whose current acceptance relied on the sample."""
    rooms = conn.execute("SELECT code FROM darkrooms ORDER BY code").fetchall()
    orders = []
    for item in rooms:
        room_code = item["code"]
        room_advisory_lock(conn, room_code)
        station = room_row(conn, room_code, lock=True)
        release = _current_release(conn, room_code, station["installed_serial"])
        if release is None:
            continue
        job = conn.execute(
            "SELECT id, kind, payload, result FROM jobs WHERE id=%s", (release["job_id"],),
        ).fetchone()
        if job is None or not job_uses_sample(conn, job, sample_ref):
            continue
        order = _create_disable_order(
            conn, room_code=room_code, reason="withdrawn_sample", actor=actor,
            withdrawal_id=withdrawal["id"], release_trial=release["trial_code"],
            paper_batch=release["paper_batch"],
        )
        _mark_lamp_disabled(conn, room_code, order["id"])
        orders.append(order)
    return orders


# ---------------------------------------------------------------------------
# Withdrawal submission
# ---------------------------------------------------------------------------

def _withdrawal_payload(conn, withdrawal: dict, replayed: bool) -> dict:
    orders = conn.execute(
        "SELECT * FROM lamp_disable_orders WHERE source_withdrawal=%s ORDER BY id",
        (withdrawal["id"],),
    ).fetchall()
    lamps = []
    seen = set()
    for order in orders:
        if order["room"] in seen:
            continue
        seen.add(order["room"])
        lamps.append(lamp_view(conn, order["room"]))
    returns = conn.execute(
        "SELECT * FROM prediction_returns WHERE withdrawal_id=%s ORDER BY id",
        (withdrawal["id"],),
    ).fetchall()
    return {
        "withdrawal": withdrawal,
        "replayed": replayed,
        "returned_predictions": returns,
        "disable_orders": orders,
        "disable_order": orders[0] if orders else None,
        "lamps": lamps,
    }


def withdraw_sample(conn, form, actor: str) -> dict:
    sample = conn.execute(
        "SELECT * FROM photometry_reference WHERE sample_ref=%s FOR UPDATE",
        (form.sample_ref,),
    ).fetchone()
    if sample is None:
        raise DomainError(404, f"Calibration sample {form.sample_ref} is not registered")

    if form.idempotency_key:
        keyed = conn.execute(
            "SELECT * FROM sample_withdrawals WHERE idempotency_key=%s",
            (form.idempotency_key,),
        ).fetchone()
        if keyed is not None:
            return _withdrawal_payload(conn, keyed, True)
    existing = conn.execute(
        "SELECT * FROM sample_withdrawals WHERE sample_ref=%s", (form.sample_ref,),
    ).fetchone()
    if existing is not None:
        # Retry of the same withdrawal must not open another disable order.
        return _withdrawal_payload(conn, existing, True)

    withdrawal = conn.execute(
        """
        INSERT INTO sample_withdrawals(sample_ref, reason, detail, idempotency_key, requested_by)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (form.sample_ref, normalize_reason(form.reason), form.detail,
         form.idempotency_key, actor),
    ).fetchone()

    returned = return_jobs_for_sample(conn, withdrawal, form.sample_ref)
    orders = reconcile_withdrawal_rooms(conn, withdrawal, form.sample_ref, actor)
    payload = _withdrawal_payload(conn, withdrawal, False)
    payload["returned_predictions"] = returned
    payload["disable_orders"] = orders
    payload["disable_order"] = orders[0] if orders else None
    return payload


def list_withdrawals(conn) -> list[dict]:
    return conn.execute(
        """
        SELECT w.*, (
            SELECT count(*) FROM lamp_disable_orders o WHERE o.source_withdrawal=w.id
        ) AS disable_order_count
        FROM sample_withdrawals w ORDER BY w.id DESC LIMIT 200
        """,
    ).fetchall()


# ---------------------------------------------------------------------------
# Traceability check for same-paper-class sign-offs
# ---------------------------------------------------------------------------

def traceability(conn, release: dict) -> tuple[bool, str, list[str]]:
    job = conn.execute(
        "SELECT id, status, kind, payload, result FROM jobs WHERE id=%s", (release["job_id"],),
    ).fetchone()
    if job is None or job["kind"] != "model_darkroom_fog":
        return False, "The sign-off prediction job is missing", []
    result = job["result"] if isinstance(job["result"], dict) else {}
    refs = result.get("sample_refs")
    if isinstance(refs, list) and refs:
        rows = conn.execute(
            "SELECT * FROM photometry_reference WHERE sample_ref = ANY(%s) ORDER BY sample_ref",
            (refs,),
        ).fetchall()
        known = {row["sample_ref"] for row in rows}
        if set(refs) != known or len(rows) != len(set(refs)):
            return False, "Prediction references calibration samples that cannot be found", list(refs)
        if fingerprint(rows) != result.get("training_sha256"):
            return False, "Stored prediction fingerprint does not match the traced samples", list(refs)
        return True, "The exact calibration samples used by the prediction are traceable", list(refs)
    trial = conn.execute(
        "SELECT paper_class FROM filter_trials WHERE code=%s", (release["trial"],),
    ).fetchone()
    if trial is not None and result.get("training_sha256") == fingerprint(
        all_references(conn, trial["paper_class"])
    ):
        refs = [row["sample_ref"] for row in all_references(conn, trial["paper_class"])]
        return True, "Prediction used the complete same-paper-class calibration history", refs
    return False, "Cannot determine which calibration samples the sign-off prediction used", []


def trace_check_trial(conn, code: str, actor: str) -> dict:
    trial = read_trial(conn, code)
    release = conn.execute(
        "SELECT * FROM filter_releases WHERE trial=%s", (code,),
    ).fetchone()
    if release is None:
        raise DomainError(409, "This trial has no signed shift-change acceptance to trace")
    ok, detail, refs = traceability(conn, release)
    if ok:
        return {"traceable": True, "trial": code, "room": trial["room"],
                "paper_class": trial["paper_class"], "detail": detail,
                "used_sample_refs": refs, "disable_order": None,
                "lamp": lamp_view(conn, trial["room"])}
    order = _create_disable_order(
        conn, room_code=trial["room"], reason="untraceable_signoff", actor=actor,
        release_trial=code, paper_batch=trial["paper_batch"],
    )
    _mark_lamp_disabled(conn, trial["room"], order["id"])
    return {"traceable": False, "trial": code, "room": trial["room"],
            "paper_class": trial["paper_class"], "detail": detail,
            "used_sample_refs": refs, "disable_order": order,
            "lamp": lamp_view(conn, trial["room"])}


def trace_check_room(conn, room_code: str, trial_code: str | None, actor: str) -> dict:
    station = room_row(conn, room_code)
    if trial_code:
        trial = read_trial(conn, trial_code)
        if trial["room"] != room_code:
            raise DomainError(409, "Trial does not belong to this darkroom lamp")
        return trace_check_trial(conn, trial_code, actor)
    release = _current_release(conn, room_code, station["installed_serial"])
    if release is None:
        raise DomainError(409, "The current lamp has no retained shift sign-off to trace")
    return trace_check_trial(conn, release["trial"], actor)


# ---------------------------------------------------------------------------
# Relight after redo prediction + independent strip recheck
# ---------------------------------------------------------------------------

def _resolve_order(conn, form, trial: dict | None = None):
    order = None
    order_id = getattr(form, "resolved_order_id", lambda: None)()
    order_ref = getattr(form, "resolved_order_ref", lambda: None)()
    if order_id:
        order = conn.execute(
            "SELECT * FROM lamp_disable_orders WHERE id=%s FOR UPDATE", (order_id,),
        ).fetchone()
    elif order_ref:
        order = conn.execute(
            "SELECT * FROM lamp_disable_orders WHERE order_ref=%s FOR UPDATE", (order_ref,),
        ).fetchone()
    elif trial is not None and trial["disable_order_id"]:
        order = conn.execute(
            "SELECT * FROM lamp_disable_orders WHERE id=%s FOR UPDATE",
            (trial["disable_order_id"],),
        ).fetchone()
    if order is None:
        raise DomainError(404, "Disable order credential not found")
    if trial is not None and trial["disable_order_id"] and order["id"] != trial["disable_order_id"]:
        raise DomainError(409, "Relight payload does not match the recheck case's disable order")
    return order


def find_recheck_trial_for_order(conn, room_code: str, form) -> str:
    """Resolve the recheck trial for a room-scoped relight without explicit trial."""
    order = _resolve_order(conn, form, None)
    if order["room"] != room_code:
        raise DomainError(409, "Disable order belongs to another darkroom")
    trial = conn.execute(
        """
        SELECT code FROM filter_trials
        WHERE disable_order_id=%s AND purpose='recheck'
        ORDER BY code DESC LIMIT 1
        """,
        (order["id"],),
    ).fetchone()
    if trial is None:
        trial = conn.execute(
            """
            SELECT code FROM filter_trials
            WHERE room=%s AND purpose='recheck'
              AND NOT EXISTS (SELECT 1 FROM lamp_relights lr WHERE lr.trial=filter_trials.code)
            ORDER BY code DESC LIMIT 1
            """,
            (room_code,),
        ).fetchone()
    if trial is None:
        raise DomainError(409, "No prepared recheck trial is linked to this disable order")
    return trial["code"]


def list_lamps(conn) -> list[dict]:
    return [lamp_view(conn, row["code"]) for row in conn.execute(
        "SELECT code FROM darkrooms ORDER BY code").fetchall()]


def list_orders(conn) -> list[dict]:
    return conn.execute(
        """
        SELECT o.*, w.sample_ref AS withdrawn_sample, r.trial AS release_trial
        FROM lamp_disable_orders o
        LEFT JOIN sample_withdrawals w ON w.id=o.source_withdrawal
        LEFT JOIN filter_releases r ON r.trial=o.source_release
        ORDER BY o.id DESC LIMIT 200
        """,
    ).fetchall()


def relight(conn, code: str, form, actor: str) -> dict:
    room_lookup = conn.execute("SELECT room FROM filter_trials WHERE code=%s", (code,)).fetchone()
    if room_lookup is None:
        raise DomainError(404, "Darkroom relighting trial not found")
    room_advisory_lock(conn, room_lookup["room"])

    trial, station = editable(conn, code)
    if trial["purpose"] != "recheck":
        raise DomainError(409, "Relight must be submitted on a dedicated recheck trial (purpose=recheck)")
    if conn.execute("SELECT 1 FROM lamp_relights WHERE trial=%s", (code,)).fetchone():
        raise DomainError(409, "This recheck trial already carries a relight signature")
    if (trial["current_serial"] != trial["candidate_serial"]
            or station["installed_serial"] != trial["current_serial"]):
        raise DomainError(409, "The filter must stay in its frame while the lamp is disabled")
    if form.fitted_serial != trial["candidate_serial"]:
        raise DomainError(409, "Fitted serial does not match the recheck lamp serial")
    # Reuse the physical frame/family guard; the serial is already installed here.
    from domain.installation import fit_candidate
    fit_candidate(conn, station, form.fitted_serial)

    order = _resolve_order(conn, form, trial)
    if order["room"] != trial["room"]:
        raise DomainError(409, "Disable order belongs to another darkroom")
    if order["status"] != "open":
        raise DomainError(409, "Disable order is already closed; the lamp was relit")
    if order["paper_batch"] and order["paper_batch"] != trial["paper_batch"]:
        raise DomainError(409, "Redo prediction must use the original sign-off paper batch")

    task = conn.execute(
        "SELECT kind,status,result FROM jobs WHERE id=%s", (form.job_id,),
    ).fetchone()
    meter = latest_meter(conn, code)
    if not task or task["status"] != "succeeded" or task["kind"] != "model_darkroom_fog" or meter is None:
        raise DomainError(409, "A completed redo prediction is required before relighting")
    if job_is_returned(conn, form.job_id):
        raise DomainError(409, "The redo prediction references a withdrawn sample and was returned")
    estimate = task["result"] if isinstance(task["result"], dict) else {}
    if (estimate.get("trial"), estimate.get("photometer"), estimate.get("finding")) != (
        code, meter["id"], "ready"
    ):
        raise DomainError(409, "Redo prediction did not clear the fog threshold")
    if estimate.get("training_sha256") != fingerprint(references(conn, trial["paper_class"])):
        raise DomainError(409, "Reference evidence changed since the redo prediction was run")

    witness = latest_exposure(conn, code)
    if not witness or witness["id"] != form.exposure or witness["meter_run"] != meter["id"]:
        raise DomainError(409, "A current exposed and unexposed strip pair must be recorded for the recheck")
    if witness["inspected_by"] == actor:
        raise DomainError(409, "Independent strip inspection and relight signature are required")
    observed = witness["exposed_density"] - witness["control_density"]
    if not DENSITY_MIN <= observed <= DENSITY_MAX:
        raise DomainError(409, "Independent strip shows excessive fog or reversed controls")

    relight_row = conn.execute(
        """
        INSERT INTO lamp_relights
            (relight_ref, disable_order, trial, job_id, exposure, seating_ref,
             predicted_fog, training_rmse, observed_fog, signed_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (new_ref("RL"), order["id"], code, form.job_id, form.exposure, form.seating_ref,
         estimate.get("predicted_fog"), estimate.get("training_rmse"),
         round(float(observed), 4), actor),
    ).fetchone()
    closed = conn.execute(
        "UPDATE lamp_disable_orders SET status='closed', closed_at=now() WHERE id=%s RETURNING *",
        (order["id"],),
    ).fetchone()
    state = recompute_lamp_state(conn, trial["room"])
    return {
        "relight": relight_row,
        "disable_order": closed,
        "lamp_status": state["status"],
        "status": state["status"],
        "disabled": state["status"] == "disabled",
        "installed_serial": station["installed_serial"],
        "filter_kept_in_frame": True,
        "observed_fog": float(observed),
        "lamp": lamp_view(conn, trial["room"]),
    }


def relight_for_trial(conn, code: str) -> dict | None:
    return conn.execute(
        "SELECT * FROM lamp_relights WHERE trial=%s ORDER BY id DESC LIMIT 1", (code,),
    ).fetchone()


# ---------------------------------------------------------------------------
# Lamp query and credential verification
# ---------------------------------------------------------------------------

def verify_order(conn, order: dict, relight: dict | None = None) -> dict:
    checks = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("disable_order_known", order is not None)
    add("darkroom_known",
        conn.execute("SELECT 1 FROM darkrooms WHERE code=%s", (order["room"],)).fetchone() is not None)
    if order["reason"] == "withdrawn_sample":
        withdrawal = conn.execute(
            "SELECT * FROM sample_withdrawals WHERE id=%s", (order["source_withdrawal"],),
        ).fetchone()
        add("withdrawal_record_present", withdrawal is not None,
            withdrawal["sample_ref"] if withdrawal else "")
        if withdrawal is not None:
            add("withdrawn_sample_registered",
                conn.execute("SELECT 1 FROM photometry_reference WHERE sample_ref=%s",
                             (withdrawal["sample_ref"],)).fetchone() is not None)
    else:
        add("original_signoff_retained",
            conn.execute("SELECT 1 FROM filter_releases WHERE trial=%s",
                         (order["source_release"],)).fetchone() is not None,
            order["source_release"] or "")

    if relight is None and order["status"] == "closed":
        relight = conn.execute(
            "SELECT * FROM lamp_relights WHERE disable_order=%s", (order["id"],),
        ).fetchone()

    if order["status"] == "open":
        add("lamp_currently_disabled", True, "open disable order has no relight credential")
        return {"order_ref": order["order_ref"], "status": order["status"],
                "valid": all(c["ok"] for c in checks), "checks": checks, "relight": None}

    add("relight_credential_present", relight is not None)
    if relight is not None:
        job = conn.execute("SELECT status, result FROM jobs WHERE id=%s", (relight["job_id"],)).fetchone()
        estimate = job["result"] if job and isinstance(job["result"], dict) else {}
        add("redo_prediction_succeeded", job is not None and job["status"] == "succeeded")
        add("redo_prediction_ready", estimate.get("finding") == "ready")
        exposure = conn.execute(
            "SELECT * FROM paper_exposures WHERE id=%s", (relight["exposure"],),
        ).fetchone()
        add("independent_strip_recorded", exposure is not None)
        if exposure is not None:
            add("strip_inspector_differs_from_signer",
                exposure["inspected_by"] != relight["signed_by"],
                f"inspected_by={exposure['inspected_by']}, signed_by={relight['signed_by']}")
            observed = exposure["exposed_density"] - exposure["control_density"]
            add("strip_density_within_release_window",
                DENSITY_MIN <= observed <= DENSITY_MAX, str(observed))
            add("relight_observed_matches_strip",
                relight["observed_fog"] is not None and relight["observed_fog"] == observed)
            add("redo_prediction_matches_strip_meter",
                estimate.get("photometer") == exposure["meter_run"])
        add("relight_signature_present", bool(relight["signed_by"] and relight["seating_ref"]))
        add("order_closed_after_opened",
            order["closed_at"] is not None and order["opened_at"] is not None
            and order["closed_at"] >= order["opened_at"])
        refs = estimate.get("sample_refs") if isinstance(estimate, dict) else None
        if isinstance(refs, list) and refs:
            rows = conn.execute(
                "SELECT * FROM photometry_reference WHERE sample_ref = ANY(%s) ORDER BY sample_ref",
                (refs,),
            ).fetchall()
            add("redo_training_fingerprint_matches_samples",
                fingerprint(rows) == estimate.get("training_sha256"))
    return {"order_ref": order["order_ref"], "status": order["status"],
            "valid": all(c["ok"] for c in checks), "checks": checks, "relight": relight}


def lamp_view(conn, room_code: str) -> dict:
    station = room_row(conn, room_code)
    filter_row = conn.execute(
        "SELECT * FROM red_filters WHERE serial=%s", (station["installed_serial"],),
    ).fetchone()
    state = conn.execute("SELECT * FROM lamp_states WHERE room=%s", (room_code,)).fetchone()
    orders = conn.execute(
        "SELECT * FROM lamp_disable_orders WHERE room=%s ORDER BY id", (room_code,),
    ).fetchall()
    relights = conn.execute(
        """
        SELECT lr.*, ldo.order_ref AS disable_ref
        FROM lamp_relights lr
        JOIN lamp_disable_orders ldo ON ldo.id = lr.disable_order
        WHERE ldo.room=%s ORDER BY lr.id
        """,
        (room_code,),
    ).fetchall()
    relight_by_order = {row["disable_order"]: row for row in relights}

    order_views = []
    open_orders = []
    for order in orders:
        relight = relight_by_order.get(order["id"])
        item = dict(order)
        item["relight"] = relight
        item["verification"] = verify_order(conn, order, relight)
        order_views.append(item)
        if order["status"] == "open":
            open_orders.append(order)

    active = next((item for item in order_views if item["status"] == "open"), None)
    lamp_status = "disabled" if active is not None else "lit"
    return {
        "room": {"code": station["code"], "location": station["location"],
                 "frame_family": station["frame_family"]},
        "installed_serial": station["installed_serial"],
        "filter": filter_row,
        "filter_kept_in_frame": True,
        "lamp_status": lamp_status,
        "status": lamp_status,
        "disabled": active is not None,
        "lamp_state": state,
        "active_order": active,
        "disable_order": active,
        "disable_orders": order_views,
        "relights": relights,
        "credential_check": {
            "valid": all(item["verification"]["valid"] for item in order_views),
            "checked_orders": len(order_views),
        },
    }


def order_detail(conn, order_ref: str) -> dict:
    order = conn.execute(
        "SELECT * FROM lamp_disable_orders WHERE order_ref=%s", (order_ref,),
    ).fetchone()
    if order is None:
        raise DomainError(404, "Disable order not found")
    withdrawal = conn.execute(
        "SELECT * FROM sample_withdrawals WHERE id=%s", (order["source_withdrawal"],),
    ).fetchone() if order["source_withdrawal"] else None
    release = conn.execute(
        "SELECT * FROM filter_releases WHERE trial=%s", (order["source_release"],),
    ).fetchone() if order["source_release"] else None
    relight = conn.execute(
        "SELECT * FROM lamp_relights WHERE disable_order=%s", (order["id"],),
    ).fetchone()
    return {
        "order": order,
        "withdrawal": withdrawal,
        "original_release": release,
        "relight": relight,
        "verification": verify_order(conn, order, relight),
    }


def verify_room(conn, room_code: str) -> dict:
    view = lamp_view(conn, room_code)
    return {
        "room": room_code,
        "lamp_status": view["lamp_status"],
        "valid": view["credential_check"]["valid"],
        "orders": [
            {"order_ref": item["order_ref"], "status": item["status"],
             "valid": item["verification"]["valid"], "checks": item["verification"]["checks"]}
            for item in view["disable_orders"]
        ],
    }


# ---------------------------------------------------------------------------
# Combined submission: withdrawal together with acceptance or relight
# ---------------------------------------------------------------------------

def withdraw_with_action(conn, form, actor: str) -> dict:
    from domain.contracts import RelightInput, WithdrawInput
    from domain import filter_calibration

    withdrawal_form = WithdrawInput(
        sample_ref=form.sample_ref, reason=form.reason,
        detail=form.detail, idempotency_key=form.idempotency_key,
    )
    result = withdraw_sample(conn, withdrawal_form, actor)
    if form.action is None:
        result["action"] = None
        return result

    action = form.action
    action_view = None
    try:
        with conn.transaction():
            if action.kind == "replacement":
                acceptance = filter_calibration.sign(
                    conn, action.trial, _release_input(action), actor,
                )
                action_view = {"ok": True, "kind": "replacement", "result": acceptance}
            else:
                relight_result = relight(
                    conn, action.trial,
                    RelightInput(
                        job_id=action.job_id, exposure=action.exposure,
                        fitted_serial=action.fitted_serial, seating_ref=action.seating_ref,
                        disable_ref=action.disable_ref, disable_order_id=action.disable_order_id,
                    ), actor,
                )
                action_view = {"ok": True, "kind": "relight", "result": relight_result}
    except DomainError as exc:
        # Savepoint rolled the rejected acceptance/relight back; the withdrawal
        # itself stays recorded and its disable orders remain in effect.
        action_view = {"ok": False, "kind": action.kind, "status": exc.status,
                       "detail": exc.detail}
    result["action"] = action_view
    return result


def _release_input(action):
    from domain.contracts import ReleaseInput
    return ReleaseInput(
        job_id=action.job_id, exposure=action.exposure,
        fitted_serial=action.fitted_serial, seating_ref=action.seating_ref,
    )
