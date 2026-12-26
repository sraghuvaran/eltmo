# AI with your own provider

Eltmo has no model of its own and no AI subscription. An admin connects the team's own provider, and can turn AI on or off for everyone, per feature and per project. It is **off** until an admin turns it on. While it is off nothing is sent to a provider and nobody sees the AI buttons.

## Turn it on

1. Open **Admin > AI** (without sign-in: All pages > AI).
2. Pick a provider, paste a key, press **List models** and pick one, or type its name.
3. Press **Test**. It sends one tiny question with nothing of your project in it. Then **Save**.
4. Flip the switch **AI in Eltmo**.

| Provider | What you need |
| --- | --- |
| Anthropic | An API key |
| OpenAI | An API key |
| Google Gemini | A key from Google AI Studio |
| Azure OpenAI | The resource name, a key, and the name of your deployment as the model |
| Amazon Bedrock (Claude) | The AWS region, a Bedrock API key, and the id of the model or inference profile |
| Other (OpenAI-compatible) | The address, and a key if it needs one: Ollama, vLLM, OpenRouter, Databricks, Snowflake Cortex, your own gateway |

A model on your own network (Ollama, vLLM) also needs `ELTMO_ALLOW_PRIVATE_URLS=true` on the server.

Some models ask for something of your account. Claude Opus 5.6, for example, is only available to organizations with 30-day data retention at Anthropic. The provider's message is shown when you press Test.

## Use it, step by step

**A run failed.** Open the run (Run > Jobs > Run history) and press **Explain with AI**. Read what happened, why, and how to fix it. Developers can then press **Fix … in Develop**: the file opens with the question filled in. Press **Ask**, look at the change, press **Accept the change**, then **Save**.

**Write or change a file.** Open it in Build > Develop and pick the **AI** tab below the editor. Say what you want, for example "add a column with the days between order and delivery", and press **Ask**. Green lines are new, red lines go away. **Accept the change** puts it in the editor; nothing is saved until you press **Save**. The buttons next to Ask are ready-made questions.

**Ask for a number.** Open Discover > Explore and type a question in the box at the top, like "revenue per month this year". The metrics and fields it picked appear below, and you can change them.

**Ask a data product.** Open Govern > Data products and a product, and type a question under **Ask this product**. You get a chart, made from that product's own metrics only. **Open in Explore** takes it further.

**Draft a data product.** Press **New data product** (or **Edit** on one), say what it is for and press **Draft it**. It suggests models, each with a reason, and fills in the name, title, description and domain that are still empty. Change what is not right, pick an owner, and save. On the page of the product, **Draft docs** next to a model without a description writes one for you to read and save.

**Write a query.** Open Discover > SQL, describe what you want to see and press **Write**. Read the query, then press **Run**.

**Describe a model.** Open it in the Catalog, press **Edit docs**, then **Draft what is missing**. Read the texts and save.

## See how it got to an answer

Every answer has a line **How it got to this answer**. It shows:

- **What it looked at**: the files, the models, your team's instructions and the skills that were sent along. Eltmo makes this list itself, so it is exact.
- **Its thinking**: what the model says about its steps. It shows while the model thinks, before the answer. It is the model's own account: helpful to follow, and no proof that the answer is right.

How much thinking there is to see depends on the provider and the model:

| Provider | Thinking |
| --- | --- |
| Anthropic, Amazon Bedrock | A summary, for Claude models from 4.6 on |
| OpenAI, Azure OpenAI | A summary, for reasoning models. OpenAI can ask you to verify your organization first |
| Google Gemini | A summary, for thinking models |
| Other | What the server passes on. vLLM, Ollama and OpenRouter do this for open reasoning models |

When a model has nothing to share, the answer comes without it. Thinking counts as tokens written, also when it is not shown. Eltmo does not store it.

## Teach it how your team works

Both are files in your dbt project. You find them in Build > Develop, **AI** tab, **Instructions and skills**. They go through Git, so a change is reviewed like any other. The AI uses the files of the branch or environment you are looking at: try them on your own branch first, and merge them for everyone.

**Instructions** are rules the AI follows for every question. They are in `AGENTS.md` in the folder of the dbt project. Keep them short:

```markdown
- Staging models only rename and cast.
- Names of dates end in `_date`, of timestamps in `_at`.
```

**Skills** describe how to do one kind of work, like "build a staging model". Each is a file `.agents/skills/<name>/SKILL.md`:

```markdown
---
name: staging-models
description: Use when creating or changing a staging model
---
1. One model per source table, named `stg_<source>__<table>`.
2. ...
```

The AI first gets the names and descriptions and picks at most three that fit; only those are sent in full. So the description decides: say when to use it. You can also name a skill in your question. A skill can have more Markdown files in its folder (`references/`), which are sent when the task needs them. With skills in the project, each question takes one short extra request to the provider.

Under **Ready to add** are open-source skills by dbt Labs ([dbt-agent-skills](https://github.com/dbt-labs/dbt-agent-skills), Apache-2.0): dbt modeling, unit tests and the semantic layer. Adding one copies its files into your project, where you can change them. They were written for tools that can also run commands; Eltmo tells the AI to leave such steps to you.

`AGENTS.md` and `.agents/skills` are open conventions ([agents.md](https://agents.md), [agentskills.io](https://agentskills.io)), so other AI coding tools can read the same files.

Instructions and skills guide the AI and give it no rights. Whatever they say, no rows of data are sent, a person accepts every change, a query must be read-only, and scripts in a skill are never run. They are sent to your provider, so do not write secrets in them; the project's stored secrets are taken out.

## What it does

| Where | What | Who |
| --- | --- | --- |
| A failed run | **Explain with AI**: what happened, why, and how to fix it. **Fix in Develop** opens the file with the question filled in | Viewers and up |
| Develop, the **AI** tab | Change, write or explain the open file. A change is shown line by line; Accept puts it in the editor, not saved yet, and Undo takes it out | Developers |
| Catalog, **Edit docs** | **Draft what is missing** fills empty descriptions, **Rewrite** replaces one. You read them and save | Developers |
| Explore | Ask in your own words. The AI picks metrics and fields, and the page works out the numbers as always, so they match your reports | Everyone |
| A data product | Ask in your own words, as in Explore, but only of the metrics that are worked out from the product's own models. A field or a filter that would need another model is refused | Everyone |
| Data products, **Draft it** | Suggests models and writes the texts that are still empty. It never suggests an owner, a status or a certification | Developers |
| SQL page | Describe a query. It is checked to be read-only and put in the editor; you run it | Everyone |

The AI never saves a file, runs a query, starts a run or commits anything.

The admin page also sets **who may use it** (everyone, viewers and up, data stewards and up, developers and up, admins only), which features are on, and a limit of **tokens a month**. At the limit AI stops until the next month. The limit is checked before each question, so the last one can go a little over it.

## Per project

In the project's **Settings**, a project admin picks one of:

- **Use the provider of this installation** (the default).
- **Use our own provider and key**, with its own monthly limit. The bill goes to that key.
- **No AI in this project.**

The switch on the admin page always wins: off there is off in every project.

## What your provider gets to see

- The question, the file it is about (Develop), the failed run it is about (its command, errors and the code of what failed), and names, types, tests and descriptions of the models, sources and metrics that matter for it. For a data product also the names and descriptions of the other products. The team's instructions and the skills that fit.
- **Never rows of data.** For a question in Explore the values of a field ("Texas") are looked up by Eltmo itself, with what that person may see, and are not sent.
- Never `profiles.yml`, files with `secret` in their name, `.env` files or CSV files. A file that contains one of the project's stored secrets is refused.
- Error messages can quote a value from the data. E-mail addresses, passwords in addresses, stored secrets and the values that PostgreSQL, DuckDB and Snowflake quote for broken rules and failed conversions are taken out first. This works by pattern, so an unusual message can still hold a value. If that is not acceptable, turn **Explain failed runs** off.
- Names of sensitive columns are sent (a model cannot be described without them), their values are not.

What your provider does with it is up to your agreement with them.

Eltmo does not store questions, answers or thinking, and asks OpenAI and Azure OpenAI not to store them where it uses the interface that would (their `store` setting). It keeps, for 400 days, who used which feature and model and how many tokens it took. The audit log has a line for each request (feature, address and model) and for each change of the settings, without the key.

## Safety

- The key is stored encrypted and never shown again. It can also be a reference to your vault (`${vault:…}`, `${aws-sm:…}`, `${azure-kv:…}`, see [Secrets](secrets.md)); only on the admin page, because a project admin could otherwise read any secret of the vault.
- Changing the provider or the address forgets the key, so it cannot be sent somewhere else by someone who does not know it.
- The address is checked like every address an admin types: no cloud metadata, no private network unless allowed, no redirects.
- An answer is shown without images and links, so a text hidden in a model or an error cannot make the browser send something out.

## API

| Call | |
| --- | --- |
| `GET`, `PUT /api/ai-settings`; `POST …/test`, `…/models` | Admins |
| `GET`, `PUT /api/projects/{id}/ai-settings`; `POST …/test`, `…/models` | Project admins |
| `GET /api/projects/{id}/ai` | What the caller can use |
| `POST /api/projects/{id}/ai/edit`, `/docs`, `/explore`, `/sql`, `/product`; `POST /api/runs/{id}/ai/explain` | An answer as one JSON object per line: `looked`, `step`, `thinking`, `text` (a piece), `wait`, then `done` or `error` |
| `GET /api/projects/{id}/ide/skills`; `POST` with the name of a starter skill | What the team wrote down for the AI. Adding one is for developers |
