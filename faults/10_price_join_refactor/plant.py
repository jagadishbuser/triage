def plant(ws):
    path = ws.repo / "transform" / "models" / "marts" / "fct_price_daily.sql"
    sql = path.read_text()
    old = """with daily as (

    select
        bars.symbol,
        symbols.commodity,"""
    new = """with commodities as (

    select distinct commodity, exchange from {{ ref('ref_symbols') }}

),

daily as (

    select
        bars.symbol,
        symbols.commodity,"""
    join_old = """    inner join {{ ref('ref_symbols') }} as symbols
        on bars.symbol = symbols.symbol
    where bars.bar_interval = '1d'"""
    join_new = """    inner join {{ ref('ref_symbols') }} as lookup
        on bars.symbol = lookup.symbol
    inner join {{ ref('ref_symbols') }} as symbols
        on lookup.commodity = symbols.commodity
    inner join commodities
        on symbols.commodity = commodities.commodity
    where bars.bar_interval = '1d'"""
    assert old in sql and join_old in sql, "fct_price_daily changed; update the fault"
    path.write_text(sql.replace(old, new).replace(join_old, join_new))
    ws.commit_all("Refactor fct_price_daily to look symbols up through their commodity")
