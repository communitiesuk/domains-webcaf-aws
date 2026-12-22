from django.apps import AppConfig


class WebcafConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "webcaf.webcaf"
    label = "webcaf"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        from webcaf.session import start_timeout_at_sign_in

        from .frameworks import execute_routers

        execute_routers()
        user_logged_in.connect(start_timeout_at_sign_in, dispatch_uid="webcaf-start-timeout-at-sign-in")
