-- 校准纸样撤样、在用红灯停用单与复亮凭据（规则增补 030）
-- 撤样只登记“已撤回”标记，不删除 photometry_reference 原行，保证旧签单与凭据可核对。

ALTER TABLE filter_trials DROP CONSTRAINT IF EXISTS filter_trials_check;
ALTER TABLE filter_trials ADD COLUMN purpose text NOT NULL DEFAULT 'changeover'
    CHECK (purpose IN ('changeover', 'recheck'));
ALTER TABLE filter_trials ADD COLUMN disable_order_id bigint;

CREATE TABLE sample_withdrawals (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sample_ref text NOT NULL UNIQUE REFERENCES photometry_reference(sample_ref),
    reason text NOT NULL DEFAULT 'damp'
        CHECK (reason IN ('damp', 'moisture', 'damaged', 'unclear')),
    detail text,
    idempotency_key text UNIQUE,
    requested_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 停用单：一次撤样在每间暗房至多一张（source_withdrawal+room 唯一）；
-- “同纸类签单查不清用样”按原换档签单幂等开单（部分唯一索引）。
CREATE TABLE lamp_disable_orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_ref text NOT NULL UNIQUE,
    room text NOT NULL REFERENCES darkrooms(code),
    reason text NOT NULL CHECK (reason IN ('withdrawn_sample', 'untraceable_signoff')),
    source_withdrawal bigint REFERENCES sample_withdrawals(id),
    source_release text REFERENCES filter_releases(trial),
    paper_batch text REFERENCES paper_batches(batch),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    opened_by text NOT NULL REFERENCES users(username),
    opened_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    CONSTRAINT lamp_disable_origin_ck CHECK (
        (reason = 'withdrawn_sample' AND source_withdrawal IS NOT NULL)
        OR (reason = 'untraceable_signoff' AND source_release IS NOT NULL)
    ),
    UNIQUE (source_withdrawal, room)
);

CREATE UNIQUE INDEX lamp_disable_untraceable_release_ux
    ON lamp_disable_orders(source_release)
    WHERE reason = 'untraceable_signoff';

CREATE TABLE lamp_states (
    room text PRIMARY KEY REFERENCES darkrooms(code),
    status text NOT NULL DEFAULT 'lit' CHECK (status IN ('lit', 'disabled')),
    active_order_id bigint REFERENCES lamp_disable_orders(id),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- 复亮凭据：一张停用单对应一次合格的重做预测 + 独立纸条复验 + 签字。
CREATE TABLE lamp_relights (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    relight_ref text NOT NULL UNIQUE,
    disable_order bigint NOT NULL UNIQUE REFERENCES lamp_disable_orders(id),
    trial text NOT NULL REFERENCES filter_trials(code),
    job_id bigint NOT NULL REFERENCES jobs(id),
    exposure bigint NOT NULL REFERENCES paper_exposures(id),
    seating_ref text NOT NULL UNIQUE,
    predicted_fog numeric(8,6),
    training_rmse numeric(8,7),
    observed_fog numeric(7,4),
    signed_by text NOT NULL REFERENCES users(username),
    signed_at timestamptz NOT NULL DEFAULT now()
);

-- 撤样先记时，引用了被撤纸样的旧预测在此登记“退回”，签字/复亮不得再使用。
CREATE TABLE prediction_returns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id bigint NOT NULL REFERENCES jobs(id),
    withdrawal_id bigint NOT NULL REFERENCES sample_withdrawals(id),
    sample_ref text NOT NULL,
    reason text NOT NULL DEFAULT 'withdrawn_calibration_sample',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, withdrawal_id)
);

ALTER TABLE filter_trials
    ADD CONSTRAINT filter_trials_disable_order_fk
    FOREIGN KEY (disable_order_id) REFERENCES lamp_disable_orders(id);

INSERT INTO lamp_states(room, status)
SELECT code, 'lit' FROM darkrooms
ON CONFLICT (room) DO NOTHING;
