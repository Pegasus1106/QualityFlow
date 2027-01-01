# Cost ledger

| Period | Environment | EC2 hours | AWS cost (actual) | LLM cost (actual) | Source |
| --- | --- | ---: | ---: | ---: | --- |
| 2027-01 | Local | 0 | $0 | $0 (paid calls disabled, none made) | this repository |
| 2027-01-01 | AWS us-east-1, m7i-flex.large, ~40 min, then destroyed | ~0.67 | pending (estimate < $0.10 on-demand; Free Tier eligible) | $0 | fill in from Billing after 24 h |

Planning estimate, unchanged from [doc 06](../plan/QualityFlow_06_AWS_Deployment_and_Costs.md): about $20.31/month for
80 running hours with paid LLM off, budget $35–$40 including a $5–$10 LLM allowance and 25% contingency. These are
planning inputs as of 2026-12-31, not quotes. Replace this table with billing data after the first AWS session.
