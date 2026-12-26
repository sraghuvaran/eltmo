# Who can do what with jobs

| Action | Who |
|---|---|
| See jobs and their runs | viewer or higher in the job's environment |
| Create, edit, delete a job in **development** | developer or higher in the development environment |
| Create, edit, delete a job in **staging or production** | admin in that environment (global admin, project admin, or an admin grant on that environment) |
| Propose an edit or delete of a **file-defined** staging or production job (opens a pull request) | developer or higher in that environment |
| Set a file-defined job's variables and alert webhook | admin in that environment |
| Create a job with no environment (shared main checkout) | project admin |
| Run now, re-run, resume, cancel (also cancelling one step's run) | developer or higher in the job's environment; in **production**, admin only |

Rules are enforced by the API, not only by the UI. Moving a job needs the right on both the
old and the new environment, so a developer cannot move a dev job into production.

Scheduled runs fire as the service, not as the person who created the job. A development job
builds the development environment's branch and connection with the environment's variables
(not the developer's personal credentials). No job run waits for approval: the review is on the pull request
that brings the code into the environment.
