"""
Leads and campaign records.

campaign_upload.py      a CSV or Excel file: match the columns, check, save
campaign_duplicates.py  the same person stored twice: find and join
campaign_buckets.py     the ICP column decides the cold mail bucket
canonical_ingestion.py  how every other source (Gmail, forms, Contacts) saves a person
service.py, router.py   what Sales > Leads, Contacts and the lead page read and change

Records are never searched for or enriched automatically: the web search, AI
enrichment and AI classification were removed on 2026-12-13 (owner).
"""
