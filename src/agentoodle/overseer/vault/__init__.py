"""Owner Intelligence — Private Memory Vault.

A SEPARATE database (OWNER_VAULT_URL; default: database `owner_vault` on the same Postgres server, or a separate
SQLite file in dev) with its own SQLAlchemy Base, so agent workers never even have the tables in their metadata.
Statements and evidence are encrypted with AES-GCM; the data key is wrapped by a key-encryption key the owner holds
(OVERSEER_VAULT_KEK, or data/overseer/vault.kek generated at onboarding — print it as your recovery key)."""
