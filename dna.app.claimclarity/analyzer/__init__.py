"""ClaimClarity analyzer: bundle B1 run by a Strands agent (``analyzer.strands_agent``).

The analyzer answers a billing question by querying one customer's lake through the request's opener
(``analyzer.opener``: the DuckDB query service, ``claimclarity_lake.query_service``). Model SQL always goes through ``analyzer.sql_guard``. Escalation to
``lossless.*`` is a separate audited request that opens a new session; it is not a flag on the guard.
"""
