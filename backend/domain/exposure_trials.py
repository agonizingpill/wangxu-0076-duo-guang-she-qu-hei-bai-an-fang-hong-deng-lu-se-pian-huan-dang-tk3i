"""Pin a trial to the former filter and a traceable paper batch."""
from core.errors import DomainError
from domain.installation import fit_candidate,room


def create(conn,data,actor):
    station=room(conn,data.room,lock=True)
    disable_order_id=None
    if getattr(data,"purpose","changeover") == "recheck":
        if data.current_serial != data.candidate_serial or station["installed_serial"] != data.current_serial:
            raise DomainError(409,"Relight recheck keeps the installed filter in its frame: serials must match the installed lamp filter")
        if data.disable_ref:
            order=conn.execute(
                "SELECT * FROM lamp_disable_orders WHERE order_ref=%s FOR UPDATE",(data.disable_ref,),
            ).fetchone()
            if not order or order["room"] != data.room or order["status"] != "open":
                raise DomainError(409,"Recheck must reference an open lamp disable order")
            if order["paper_batch"] and order["paper_batch"] != data.paper_batch:
                raise DomainError(409,"Recheck must reuse the original sign-off paper batch")
            disable_order_id=order["id"]
    else:
        if station["installed_serial"] != data.current_serial or data.current_serial == data.candidate_serial:
            raise DomainError(409,"Check the current filter serial before scheduling a replacement")
        fit_candidate(conn,station,data.candidate_serial)
    return conn.execute(
        """
        INSERT INTO filter_trials(code,room,current_serial,candidate_serial,paper_batch,opened_by,purpose,disable_order_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """,
        (data.code,data.room,data.current_serial,data.candidate_serial,data.paper_batch,actor,
         getattr(data,"purpose","changeover"),disable_order_id),
    ).fetchone()


def read(conn,code,lock=False):
    query = """
    SELECT t.*,p.paper_class FROM filter_trials t JOIN paper_batches p ON p.batch=t.paper_batch WHERE t.code=%s
    """
    if lock:
        query += " FOR UPDATE OF t"
    record=conn.execute(query,(code,)).fetchone()
    if not record:
        raise DomainError(404,"Darkroom relighting trial not found")
    return record


def editable(conn,code):
    record=read(conn,code,lock=True)
    station=room(conn,record["room"],lock=True)
    if conn.execute("SELECT 1 FROM filter_releases WHERE trial=%s",(code,)).fetchone():
        raise DomainError(409,"The signed filter replacement is sealed")
    if station["installed_serial"] != record["current_serial"]:
        raise DomainError(409,"Previously installed filter serial changed during this trial")
    return record,station
