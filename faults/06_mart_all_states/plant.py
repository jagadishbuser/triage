def plant(ws):
    path = ws.repo / "transform" / "models" / "marts" / "mart_corn_belt_weekly.sql"
    sql = path.read_text()
    old = """    from {{ ref('fct_crop_condition_weekly') }} as conditions
    -- Only the major producing states; minor states would dilute the signal.
    inner join {{ ref('ref_crop_progress_states') }} as major
        on conditions.commodity = major.commodity
        and conditions.state_alpha = major.state_alpha
    where conditions.commodity = 'CORN'"""
    new = """    from {{ ref('fct_crop_condition_weekly') }} as conditions
    where conditions.commodity = 'CORN'"""
    assert old in sql, "mart SQL changed; update the fault"
    path.write_text(sql.replace(old, new))
    ws.commit_all("Count every state NASS reports in the corn belt mart")
