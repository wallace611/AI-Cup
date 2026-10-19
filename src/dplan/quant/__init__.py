"""Quantitative models (BUY / HOLD / TRIM / SELL / SWAP, docs/spec/) and their TEJ data [code].

Everything here is deterministic: no LLM. The models read the TEJ exports in data/tej/ through
dplan.quant.data and produce trade proposals that the pipeline turns into a D-Plan.
"""
