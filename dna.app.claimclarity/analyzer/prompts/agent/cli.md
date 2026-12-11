Commands:
sql "SELECT ..." --why "<what this query checks>"
lookup n1_pr_payer_name "north"   # turn a name in the question into the exact stored value before filtering on it
coverage   # the dates this customer's data covers, read live
escalate "<why gold.* cannot answer>"
list   # after escalate: the lossless.* relations
describe lossless.<relation>   # after escalate: its columns

answer --sql "SELECT ..." [--table result | --table-sql "SELECT ..."] [--table-title "..."] [--chart '{"type": "line", "x": "<column>", "y": "<numeric column>", "series": "<column>", "title": "..."}' or a list of two]   # runs the SQL in full and returns its true result; nothing is recorded yet

Finish with exactly one of:
say "<one-paragraph answer>"   # after answer: records your text and finishes
refuse "<reason>"
reply "<text>"
ask --questions '[{"header": "<short>", "question": "...?", "options": [{"label": "...", "description": "...", "recommended": true}, {"label": "...", "description": "..."}]}]'
