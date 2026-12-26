# Secrets: the encrypted store and external vaults

Eltmo keeps warehouse passwords and keys out of `profiles.yml` and out of git.

## What happens when you save a connection

When you type a password, token or key on the **Connections** page, Eltmo stores it encrypted
in its own database (with `ELTMO_SECRET_KEY`) and writes only a name into `profiles.yml`:

```yaml
prod:
  type: postgres
  host: warehouse.internal
  user: dbt
  password: "{{ env_var('ELTMO_SECRET_P1_PROD_PASSWORD') }}"
```

dbt receives the value as an environment variable when Eltmo runs it (IDE runs, jobs, CI,
metrics queries, SQLFluff), so the file is safe to commit. For a BigQuery service account key
(`keyfile_json`) only `private_key` and `private_key_id` move to the store; the rest of the key
stays readable in the file.

### Profiles that already hold secrets

If `profiles.yml` already contains passwords in plain text, the Connections page says so and
offers **Secure secrets**, which moves every one of them into the store in one step
(`POST /api/projects/{id}/connections/secure`). Values that already use `env_var()` are left
alone.

## Reading secrets from a vault

Anywhere you can type a secret (a connection's password or key, an environment's secret
variable, a PagerDuty or Opsgenie key) you can give a **reference** instead. Eltmo reads it
when it is needed and caches it for five minutes, so rotating it in the vault needs no change
in Eltmo.

| Reference | Reads from | Server settings |
| --- | --- | --- |
| `${vault:secret/data/dbt/prod#password}` | HashiCorp Vault, KV version 1 or 2. The path is the full API path; `#key` defaults to `value`. | `VAULT_ADDR`, and `VAULT_TOKEN` or AppRole (`VAULT_ROLE_ID`, `VAULT_SECRET_ID`); `VAULT_NAMESPACE` for Vault Enterprise / HCP |
| `${aws-sm:prod/warehouse#password}` | AWS Secrets Manager. Without `#key`, the whole secret string. | `pip install boto3`, and the usual AWS credentials (instance role, `AWS_PROFILE`, …) |
| `${azure-kv:my-vault/warehouse-password}` | Azure Key Vault secret `warehouse-password` in vault `my-vault`. | `pip install azure-identity azure-keyvault-secrets`, and a managed identity or `AZURE_*` credentials |

Eltmo checks that a reference can be read when you save it, and says why if not.

The server needs network access to the vault from wherever dbt runs: a separate runner (see
[runners.md](runners.md)) reads references itself, so give it the same `VAULT_*` or cloud
credentials.

## Keep the key safe

Everything in the store is encrypted with `ELTMO_SECRET_KEY` (or the generated
`/data/secret.key`). Back it up with the app database: without it the stored secrets can't be
read and have to be entered again.
