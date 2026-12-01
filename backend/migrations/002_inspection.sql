-- 错箱率抽查：开班锁定样本与抽中机会，回电席位与急件共用，按班回读各箱错箱率区间。
CREATE TABLE inspection_shifts (
    id uuid PRIMARY KEY,
    shift_date date NOT NULL,
    capacity integer NOT NULL CHECK (capacity BETWEEN 1 AND 500),
    rng_seed bigint NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'array'),
    opened_by uuid NOT NULL REFERENCES users(id),
    opened_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    UNIQUE (shift_date)
);

CREATE TABLE inspection_boxes (
    shift_id uuid NOT NULL REFERENCES inspection_shifts(id) ON DELETE CASCADE,
    box_id text NOT NULL,
    population integer NOT NULL CHECK (population BETWEEN 1 AND 100000),
    sample_size integer NOT NULL CHECK (sample_size BETWEEN 1 AND population),
    inclusion_probability numeric(12,9) NOT NULL CHECK (inclusion_probability > 0 AND inclusion_probability <= 1),
    PRIMARY KEY (shift_id, box_id)
);

CREATE TABLE inspection_slips (
    id uuid PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES inspection_shifts(id) ON DELETE CASCADE,
    box_id text NOT NULL,
    slip_code text NOT NULL,
    sample_index integer NOT NULL CHECK (sample_index >= 0),
    inclusion_probability numeric(12,9) NOT NULL,
    -- queued=已抽中但未占席；seated=已占席但尚未确认拨号（可被急件挤下）；
    -- dialing=已确认拨号（席位稳固）；bumped=被急件挤下；
    -- verified=已出最终结论（核实对错或未核原因）；unseated=关班时仍未取得结论
    state text NOT NULL CHECK (state IN ('queued','seated','dialing','bumped','verified','unseated')),
    outcome text CHECK (outcome IN ('correct','wrong')),
    unreached_reason text CHECK (unreached_reason IN ('disconnected','no_answer','bumped','unseated')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    bump_count integer NOT NULL DEFAULT 0 CHECK (bump_count >= 0),
    current_seat integer CHECK (current_seat BETWEEN 1 AND 500),
    dial_confirmed_at timestamptz,
    verified_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shift_id, box_id, sample_index),
    UNIQUE (shift_id, slip_code),
    -- 占席中（含待确认）的样本必有席位号
    CHECK ((state IN ('seated','dialing')) = (current_seat IS NOT NULL)),
    -- 终态 verified：有对错结论，或未核原因为空号/没接通/关班未占席
    CHECK (
        (state = 'verified')
        = (outcome IS NOT NULL OR unreached_reason IN ('disconnected','no_answer','unseated'))
    ),
    -- 被挤下的中间态记录 bumped 原因，后续重试成功会被覆盖
    CHECK (state <> 'bumped' OR unreached_reason = 'bumped'),
    CHECK (outcome IS NULL OR unreached_reason IS NULL)
);

CREATE INDEX inspection_slips_shift ON inspection_slips (shift_id, box_id, sample_index);
CREATE INDEX inspection_slips_pending ON inspection_slips (shift_id, state)
    WHERE state IN ('queued','seated','dialing','bumped');

CREATE TABLE inspection_urgent_calls (
    id uuid PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES inspection_shifts(id) ON DELETE CASCADE,
    urgent_key text NOT NULL,
    contact text NOT NULL,
    note text,
    current_seat integer CHECK (current_seat BETWEEN 1 AND 500),
    state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','completed')),
    bumped_slip_id uuid REFERENCES inspection_slips(id),
    registered_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (shift_id, urgent_key)
);

-- 每个席位至多一条在效占席记录；抽查占席与急件占席互斥。
CREATE TABLE inspection_seat_occupancy (
    shift_id uuid NOT NULL REFERENCES inspection_shifts(id) ON DELETE CASCADE,
    seat_no integer NOT NULL CHECK (seat_no BETWEEN 1 AND 500),
    slip_id uuid REFERENCES inspection_slips(id),
    urgent_id uuid REFERENCES inspection_urgent_calls(id),
    -- false=尚未确认拨号，可被晚到急件挤下；true=已确认拨号或急件已登记，席位稳固
    marked boolean NOT NULL DEFAULT false,
    assigned_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (shift_id, seat_no),
    CHECK ((slip_id IS NOT NULL)::int + (urgent_id IS NOT NULL)::int = 1)
);

CREATE INDEX inspection_seat_unmarked ON inspection_seat_occupancy (shift_id, assigned_at DESC, seat_no DESC)
    WHERE marked = false;
