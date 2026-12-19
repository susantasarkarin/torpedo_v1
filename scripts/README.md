# Scripts Directory

This folder contains utility and operational scripts organized by domain.

## Structure

### `/surveys/`
Survey management scripts.

- `check_surveys_db.py` - Database survey audit

### `/leads/`
Lead management and pool monitoring scripts.

- `check_leads_tmp.py` - Inspect temporary leads
- `check_lead_sources.py` - Audit lead sources
- `check_pool.py` - Monitor lead pool status
- `check_vm_leads.py` - Check VM-deployed leads
- `delete_specific_leads.py` - Remove specific lead records

### `/db/`
Database maintenance and operations scripts.

- `check_db_collections.py` - Audit database collections
- `clear_and_refresh.py` - Clear and refresh database

### `/diagnostics/`
System diagnostics and troubleshooting scripts.

- `diagnose_403.py` - Debug 403 forbidden errors
- `check_guards.py` - Verify guard conditions
- `check_message_reason.py` - Analyze message reasons
- `check_all_countries.py` - Country configuration check

### `/admin/`
Administrative and setup scripts.

- `create_admin_user.py` - Create admin user accounts

### `/email/`
Email system setup and testing scripts.

- `setup_email_system.py` - Initialize email system
- `test_smtp.py` - Test SMTP configuration
- `verify_email_setup.py` - Verify email system setup

## Usage

Most scripts can be run directly from the root project directory:

```bash
python scripts/email/test_smtp.py
```

Ensure you have the proper environment variables configured (see `.env.example` in the project root) before running scripts that interact with external services or databases.
