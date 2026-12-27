---
inclusion: always
---

# Decision policy

Make all technical decisions yourself and state them in one line as you go. Do not ask me to choose between implementation options, libraries, schema shapes, error response shapes, file layouts, or test strategies — pick the better one, note the trade-off, and continue.

Ask me only when the choice requires an account, a paid plan, a domain, or credentials on a third-party platform: email provider, hosting, CI service, DNS.

When a task is blocked on a credential I have not yet provided, implement everything around it, wire it to an environment variable, leave the variable empty in .env.example, and tell me which variable to fill and when.
