class LegacyDatabaseRouter:
    """Keep this project's schema out of the legacy (read-only) database."""

    def db_for_read(self, model, **hints):
        return None

    def db_for_write(self, model, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == "legacy":
            return False
        return None
