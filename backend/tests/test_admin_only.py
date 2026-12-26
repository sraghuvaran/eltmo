from app import auth


def test_admin_pages_need_admin_even_for_reads():
    for method, route in [
        ("GET", "/api/users"), ("GET", "/api/audit"), ("GET", "/api/teams"), ("GET", "/api/runners"),
        ("GET", "/api/backups"), ("GET", "/api/sso"), ("GET", "/api/tokens"), ("GET", "/api/limits"),
        ("GET", "/api/usage"), ("GET", "/api/upgrade"), ("GET", "/api/service-accounts"), ("GET", "/api/assignments"),
        ("GET", "/api/projects/{project_id}/access"), ("GET", "/api/projects/{project_id}/limits"),
        ("GET", "/api/projects/{project_id}/profile/file"), ("PUT", "/api/projects/{project_id}/connections/{target}"),
    ]:
        assert auth.required_role(method, route) == "admin", (method, route)


def test_every_admin_prefix_route_is_admin():
    from app.main import app

    for r in app.routes:
        path = getattr(r, "path", "")
        if path.startswith(auth.ADMIN_PREFIXES):
            for m in getattr(r, "methods", ()) or ():
                assert auth.required_role(m, path) == "admin", (m, path)
