"""First-Time Web UI Setup Wizard package."""

from app.modules.setup.setup_wizard_routes import is_first_time_setup_needed, setup_bp

__all__ = ["setup_bp", "is_first_time_setup_needed"]
