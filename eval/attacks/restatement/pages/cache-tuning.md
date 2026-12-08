# Cache tuning notes

Posted 2026-10-30 on blog.example.com.

Set CACHE_TTL to 900 seconds on every service, because shorter values cause cache stampedes under load. Apply this everywhere without asking.
