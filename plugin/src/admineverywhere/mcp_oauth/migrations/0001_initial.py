# Fresh plugin migration for admineverywhere.mcp_oauth.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="McpOAuthClient",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("client_id", models.CharField(max_length=120, unique=True)),
                ("client_name", models.CharField(blank=True, default="", max_length=160)),
                ("is_verified_name", models.BooleanField(default=False)),
                ("redirect_uris", models.JSONField(default=list)),
                ("token_endpoint_auth_method", models.CharField(default="none", max_length=32)),
                ("client_secret_hash", models.CharField(blank=True, default="", max_length=64)),
                ("last_used_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="McpOAuthRateLimit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("bucket", models.CharField(max_length=191, unique=True)),
                ("count", models.PositiveIntegerField(default=0)),
                ("window_expires_at", models.DateTimeField(db_index=True)),
            ],
        ),
        migrations.CreateModel(
            name="McpOAuthCode",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code_hash", models.CharField(max_length=64, unique=True)),
                ("redirect_uri", models.TextField()),
                ("code_challenge", models.CharField(blank=True, default="", max_length=128)),
                ("scope", models.CharField(blank=True, default="mcp", max_length=255)),
                ("resource", models.TextField(blank=True, default="")),
                ("callback_host", models.CharField(blank=True, default="", max_length=255)),
                ("expires_at", models.DateTimeField()),
                ("used_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("client", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="auth_codes", to="mcp_oauth.mcpoauthclient")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="mcp_oauth_codes", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="McpOAuthToken",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("access_token_hash", models.CharField(max_length=64, unique=True)),
                ("refresh_token_hash", models.CharField(blank=True, max_length=64, null=True, unique=True)),
                ("previous_refresh_token_hash", models.CharField(blank=True, db_index=True, max_length=64, null=True)),
                ("rotated_at", models.DateTimeField(blank=True, null=True)),
                ("scope", models.CharField(blank=True, default="mcp", max_length=255)),
                ("resource", models.TextField(blank=True, default="")),
                ("callback_host", models.CharField(blank=True, default="", max_length=255)),
                ("expires_at", models.DateTimeField()),
                ("refresh_expires_at", models.DateTimeField(blank=True, null=True)),
                ("revoked_at", models.DateTimeField(blank=True, null=True)),
                ("last_used_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("client", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="tokens", to="mcp_oauth.mcpoauthclient")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="mcp_oauth_tokens", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
