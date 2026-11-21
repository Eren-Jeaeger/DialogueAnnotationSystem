"""Quick diagnostic script to verify Supabase connection and tables."""
import os
import sys
from pathlib import Path
import requests

HERE = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv
    load_dotenv(HERE / ".env")
    load_dotenv(HERE.parent / ".env")
except ImportError:
    pass

url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
key = os.getenv("SUPABASE_KEY", "").strip()

print("=" * 60)
print("DevSetLabel Supabase Connection Diagnostic")
print("=" * 60)

if not url or not key:
    print("\n[INFO] No SUPABASE_URL or SUPABASE_KEY detected in .env file.")
    print("-> The application is currently using LOCAL SQLITE mode.")
    print("-> To use Supabase, copy 'interface/.env.example' to 'interface/.env' and fill in your keys.\n")
    sys.exit(0)

print(f"Project URL : {url}")
print(f"API Key     : {key[:12]}...{key[-6:] if len(key) > 18 else ''}")

headers = {
    "apikey": key,
    "Authorization": f"Bearer {key}",
    "Content-Type": "application/json",
}

# Test 1: Check connectivity and 'users' table
try:
    r_users = requests.get(f"{url}/rest/v1/users?select=count", headers=headers, timeout=10)
    if r_users.status_code == 404 or "relation" in r_users.text:
        print("\n[ERROR] Table 'users' does not exist in Supabase!")
        print("-> Action: Open Supabase Dashboard -> SQL Editor -> Run 'interface/supabase_schema.sql'")
        sys.exit(1)
    elif not r_users.ok:
        print(f"\n[ERROR] Connection failed (HTTP {r_users.status_code}): {r_users.text}")
        print("-> Check if your SUPABASE_URL and SUPABASE_KEY are correct.")
        sys.exit(1)
    else:
        print("\n[OK] 'users' table is present and accessible.")
except Exception as e:
    print(f"\n[ERROR] Network error connecting to Supabase: {e}")
    sys.exit(1)

# Test 2: Check 'user_languages' table
try:
    r_langs = requests.get(f"{url}/rest/v1/user_languages?select=count", headers=headers, timeout=10)
    if not r_langs.ok:
        print("\n[ERROR] Table 'user_languages' does not exist in Supabase!")
        print("-> Action: Run 'interface/supabase_schema.sql' in the Supabase SQL Editor.")
        sys.exit(1)
    else:
        print("[OK] 'user_languages' table is present and accessible.")
except Exception as e:
    print(f"\n[ERROR] Network error checking user_languages: {e}")
    sys.exit(1)

# Test 3: Check 'labels' table
try:
    r_labels = requests.get(f"{url}/rest/v1/labels?select=count", headers=headers, timeout=10)
    if not r_labels.ok:
        print("\n[ERROR] Table 'labels' does not exist in Supabase!")
        print("-> Action: Run 'interface/supabase_schema.sql' in the Supabase SQL Editor.")
        sys.exit(1)
    else:
        print("[OK] 'labels' table is present and accessible.")
except Exception as e:
    print(f"\n[ERROR] Network error checking labels: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("ALL CHECKS PASSED: Your Supabase database is ready for DevSetLabel!")
print("=" * 60)
