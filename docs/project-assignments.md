# Assigning projects to people, teams and SSO groups

Admin > **Project assignments** (`/assignments`) has two views. **By project** (the default): pick a project, see
who has access, add people or teams in bulk with a role, change a role or remove someone, each saved at once.
**By person or team**: pick one and set their role in every project, then save. Both use searchable pickers and set
the whole-project grant; per-environment grants stay on each project's Access page (linked from the project view).

* **Hide until assigned.** Projects can be *restricted* (only assigned people see them). The checkbox
  "Hide new projects from everyone until they are assigned" restricts every newly created project.
  Global admins always see everything.
* **Teams** get roles the same way, so assigning a team assigns all its members.
* **SSO groups.** Admin > Single sign-on > *Projects*: "group X is a developer in project Y". Applied at each
  sign-in: members get the role (highest rule wins), and lose it when they leave the group. Those grants show
  "via sign-in". A grant an admin made by hand for the whole project is never replaced. Groups can also map to
  teams, which carry project grants.
* **Audit log.** Every assignment, grant removal and default change is recorded in words, for example
  "assigned dev: developer in analytics; removed from finance".

API: `GET/PUT /api/assignments`, `PUT /api/assignments/defaults` (global admins), plus `project_groups` in `/api/sso`.
