# Screening evaluation set

`adverts.jsonl` holds one advert per line: `id`, `label` (`scam` or `genuine`), `company`, `source`, `text`.

**The 16 adverts that ship here are synthetic seeds written to exercise the pipeline** (paraphrased fees, Swahili wording, negation such as "we never charge a fee", genuine adverts that use urgent or "no experience" wording). They are not real adverts and are not evidence of accuracy. Replace or extend them with real Kenyan adverts you have verified, set `"source"` to where each came from, and keep the file free of personal data (phone numbers and emails of real people).

Run (uses the configured LLM provider, so it costs a little per advert):

    python manage.py evaluate_screening
    python manage.py evaluate_screening --checks      # also run the live RDAP and NEA checks
    python manage.py evaluate_screening --file other.jsonl

A "positive" is an advert the screening flags. Two cut-offs are reported: Medium or High, and High only. Adverts the LLM could not assess are listed and left out of the counts.
