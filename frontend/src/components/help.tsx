import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import Icon from './Icon'

export const DOCS_BASE = 'https://github.com/sraghuvaran/eltmo/blob/main/docs/'

interface Topic {
  title: string
  about: string
  tips: string[]
  docs?: [label: string, file: string][]
}

// What each page is for and how to get the most out of it. Keyed by the page's path in a project.
export const TOPICS: Record<string, Topic> = {
  '': {
    title: 'Projects',
    about: 'A project is one dbt project (in one git repository). Add it once; everyone on the team then works in their own workspace.',
    tips: [
      'Add a project from a GitHub URL, or try the retail sample first: it runs on DuckDB and needs no warehouse.',
      'Private GitHub repositories need a token (Settings) or each person connecting their own GitHub account (Account).',
    ],
    docs: [['Getting started', 'getting-started.md'], ['Install and first run', 'install.md'], ['Deploying Eltmo', 'deploy.md']],
  },
  overview: {
    title: 'Home',
    about: 'The state of the project at a glance: the last build, the models and tests, and what to do next.',
    tips: ['Press ⌘K (Ctrl+K) anywhere to search models, columns and docs.', 'Build the project once so the catalog, lineage and quality pages fill in.'],
  },
  develop: {
    title: 'Develop',
    about: 'The in-app IDE: edit models, run them, preview results and see lineage for the file you are on.',
    tips: ['Ctrl+Enter previews the current model without writing to the warehouse.', 'Use dbt commands in the toolbar to run, test or build only what you changed.', 'Your edits live in your own workspace branch. Commit and push from Git when you are ready.'],
    docs: [['SQL runner', 'sql.md'], ['Variables and env vars', 'variables.md']],
  },
  ingest: {
    title: 'Ingestion',
    about: 'Load data into the warehouse with dlt pipelines, then build on it with dbt.',
    tips: ['Ingestion pipelines are code in your repository, so they go through the same branch and pull-request flow as models.'],
    docs: [['Ingestion with dlt', 'ingestion.md']],
  },
  git: {
    title: 'Git',
    about: 'Review changes, commit, push and open a pull request without leaving the app.',
    tips: ['Commits use your GitHub identity when you have connected your account in Account.', 'Send work to Staging, and promote it to Production, from the Deploy page.'],
  },
  ci: {
    title: 'Pull request CI',
    about: 'See what a pull request changes: models affected downstream, data differences and failing tests.',
    tips: ['Every environment can build a pull request into a throwaway schema so reviewers can compare data.'],
  },
  quality: {
    title: 'Code quality',
    about: 'Linting and project rules (naming, tests and docs coverage) before code is merged.',
    tips: ['Fix findings from the list, or tune the rules in the project’s lint config.'],
  },
  packages: {
    title: 'Packages',
    about: 'Install and update dbt packages such as dbt_utils, Elementary and dbt-expectations.',
    tips: ['Add Elementary here to turn on the observability and data quality pages.'],
    docs: [['Data quality', 'data-quality.md']],
  },
  runs: {
    title: 'Runs',
    about: 'Every dbt command that ran, with logs, timings and the models that succeeded or failed.',
    tips: ['Open a run to see the model timings and download its artifacts.'],
  },
  jobs: {
    title: 'Jobs',
    about: 'Scheduled and on-demand dbt runs: schedules, steps, retries and dependencies between jobs.',
    tips: ['A job runs in one environment. Build it in Development, then send it on from its page: that opens a pull request, and the job goes live when it is merged. Tick "run when the branch changes" for a job that should rebuild right after a merge, or add a data trigger to run it when its data arrives.', 'Export a job graph as an Airflow DAG when you want to orchestrate elsewhere.'],
    docs: [['Runner pools', 'runners.md'], ['Data triggers', 'data-triggers.md'], ['Safe publishing', 'safe-publishing.md']],
  },
  releases: {
    title: 'Releases',
    about: 'Release notes written for you each time new code reaches Staging or Production, as a list and as a calendar, and one you write yourself for a sprint.',
    tips: ['Sprints joins everything that reached Production between two days into one set of notes. Edit it, then share it in Slack, Teams or email.', 'Roll back on a release opens a pull request that undoes it. The code goes back when that is merged; the data stays until jobs build it again.', 'A release lists the pull requests that went out and the models, seeds, pipelines and jobs they changed. Edit the wording, or write it again from the commits.', 'Add a Slack, Teams or email channel for "New release notes are published" under Alerts to announce them.', 'Download the Changelog for one markdown file of every release.'],
    docs: [['Release notes', 'release-notes.md']],
  },
  environments: {
    title: 'Environments',
    about: 'Development, staging and production. Each has its own git branch and its own database connection.',
    tips: ['Merging a pull request moves code into Staging or Production. It runs nothing: jobs build it there, by schedule, by hand, or when the branch changes if you turn that on.', 'Viewing staging or production is read-only: open it from the Deploy page with "Browse".'],
    docs: [['Variables and secrets', 'variables.md'], ['Secrets', 'secrets.md']],
  },
  deploy: {
    title: 'Deploy',
    about: 'Your work, staging and production side by side: what is live, what is waiting, and the next step.',
    tips: ['Merging a pull request moves the code to that environment’s branch. Nothing runs on a merge: run the environment’s jobs, or let their schedule pick the new code up. Press Promote to open the pull request into the next environment.', 'Protect the production branch on GitHub to require a review before merging.'],
    docs: [['Deploying', 'deploying.md']],
  },
  deployments: {
    title: 'History',
    about: 'What ran in each environment, from which commit, and who started it.',
    tips: ['To roll back, revert the pull request on GitHub (or from Git), then run the environment’s job again.'],
  },
  sql: {
    title: 'SQL',
    about: 'Run ad-hoc SQL against any connection and save queries as models.',
    tips: ['Results are limited to protect the warehouse. Masked columns stay masked.'],
    docs: [['SQL runner', 'sql.md']],
  },
  catalog: {
    title: 'Catalog',
    about: 'Every model, source, seed and test with its documentation, owners and columns.',
    tips: ['Open a model for column lineage, data profile, tests and its contract.', 'Documented and tested models score higher in Health.'],
  },
  lineage: {
    title: 'Lineage',
    about: 'How models depend on each other, down to the column.',
    tips: ['Select a node and use “upstream” or “downstream” to trace where data comes from or goes.'],
  },
  metrics: {
    title: 'Explore',
    about: 'Put your dbt metrics together: drag fields to rows, columns, values and filters, and read the answer as a table or chart.',
    tips: ['Click a field to add it, or drag it to the shelf you want. On a phone, tap Add fields.', 'Click a field on a shelf to sort, move or filter it, or to show a date per week, month or year.', 'Click a value in the table to look at only that; Back undoes any step.', 'Totals are worked out by MetricFlow, so the total of an average is right.', 'Copy the address to share exactly what you see, save it for the team, or add it to a report.'],
    docs: [['Explore', 'explore.md'], ['Semantic Layer API', 'semantic-layer.md']],
  },
  glossary: {
    title: 'Glossary',
    about: 'Business terms with definitions, owners and links to the models that implement them.',
    tips: ['Say how terms belong together: Net revenue is part of Revenue. It shows on both terms, in Explore and on data products.', 'Import and export the glossary as YAML to start from an existing list.'],
    docs: [['Templates and glossary', 'templates-glossary.md']],
  },
  governance: {
    title: 'Governance',
    about: 'Owners, PII tags and masking, contract change control and certification.',
    tips: ['Tag a column as PII once and it is masked everywhere data is shown.', 'Where sensitive data goes lists the models, reports, dashboards and people each tagged column reaches.', 'Open a domain to see its products, models, terms, contracts and what needs work.', 'Tick several models to give them the same owner, team, domain or status at once.'],
    docs: [['Governance', 'governance.md']],
  },
  todo: {
    title: 'To do',
    about: 'Every open governance item in one list: what is yours, and what nobody looks after yet.',
    tips: ['Yours is what names you or your team as owner or data steward, and what falls in the domains a steward looks after.', 'Not sensitive stops a column from being suggested again. Governance lists what was waved away, to undo it.', 'Certified models, active products, approved terms and access come back for review on a date an admin sets.'],
    docs: [['Governance', 'governance.md']],
  },
  reports: {
    title: 'Reports',
    about: 'Charts and tables written in markdown with Evidence, on the data of the environment you are viewing.',
    tips: ['Charts use the metrics defined in dbt, so a number is the same here, on the Explore page and in the API.', 'Edit report adds charts by dragging metrics together, tables, filters for viewers, tabs, maps and text without writing code. Click a chart to filter the others.', 'Write dbt.orders to read the orders model: the same report then works in Development, Staging and Production.', 'Sensitive columns are masked in reports as they are on the SQL page.', 'Share limits a report or folder to teams and people: in Development through a pull request, in Production at once by an admin. It hides the report, not the tables behind it.', 'Charts are kept for 5 minutes, or until dbt builds again. Refresh asks the warehouse again.', 'A report reaches Production the way a model does: commit it and send it from Deploy.'],
    docs: [['Reports', 'reports.md']],
  },
  dashboards: {
    title: 'Dashboards',
    about: 'Dashboards synced from your BI tools, joined to the models they read so lineage runs from source to dashboard.',
    tips: ['Use a read-only account in the BI tool. Eltmo reads dashboard definitions, never the data.', 'Write dbt exposures to keep the dashboards in your repository too.', 'Channels can subscribe to broken dashboards and to pull requests that would break one.'],
    docs: [['BI dashboards', 'bi-dashboards.md']],
  },
  contracts: {
    title: 'Data contracts',
    about: 'Agreements about the shape and quality of a dataset between its producers and consumers.',
    tips: ['Consumers can sign up to a contract and are asked to acknowledge changes.'],
    docs: [['Data contracts', 'data-contracts.md']],
  },
  products: {
    title: 'Data products',
    about: 'Groups of models a team publishes together, with an owner, domain, optional contract and quality targets.',
    tips: ['Each product is a YAML file in products/, reviewed like code.', 'The readiness list shows what is still missing: owner, tests, certification, a contract.'],
    docs: [['Data products', 'data-products.md']],
  },
  usage: {
    title: 'Usage',
    about: 'Which tables people query, from the warehouse query log and the SQL page, and which models are safe to retire.',
    tips: ['Only counts are kept, never query text.', 'A model is safe to retire when nobody queries it and nothing downstream, no dashboard and no contract consumer needs it.'],
    docs: [['Usage and deprecations', 'data-products.md']],
  },
  deprecations: {
    title: 'Deprecations',
    about: 'Announce that a model will be removed, tell everyone who relies on it, and remove it once nothing reads it.',
    tips: ['Announcing writes deprecation_date into the model YAML; removal still goes through a pull request.', 'Channels can subscribe to "A model is deprecated".'],
    docs: [['Usage and deprecations', 'data-products.md']],
  },
  monitor: {
    title: 'Issues',
    about: 'Everything broken right now in this environment: failed jobs, tests, freshness, contracts and anomaly monitors, one row per model.',
    tips: ['Acknowledge an issue to tell the team you are on it, mark it mitigated when a fix is in, or assign it to someone.', 'On-call tab: rotations that are paged and assigned when a failing issue opens, and escalated when nobody acknowledges it.', 'Set meta.owner on a model so its issues show who owns them.', 'An issue clears by itself when the next run passes.'],
    docs: [['Monitor and incidents', 'monitor.md']],
  },
  observability: {
    title: 'Observability',
    about: 'Freshness, volume and schema anomalies from Elementary’s tables in your warehouse.',
    tips: ['Install the Elementary package and run it once to see results here.'],
    docs: [['Data quality', 'data-quality.md']],
  },
  'data-quality': {
    title: 'Data quality',
    about: 'Profiling, suggested tests, monitors, failing rows and quality scores.',
    tips: ['Profiling samples the data in the warehouse; nothing is pulled out of it.'],
    docs: [['Data quality', 'data-quality.md']],
  },
  health: {
    title: 'Health and cost',
    about: 'Scorecards for documentation, tests and ownership, plus warehouse cost and performance advice.',
    tips: ['Open a score to see exactly which models to fix.'],
    docs: [['Health scorecards', 'health.md']],
  },
  alerts: {
    title: 'Alerts and SLAs',
    about: 'Get told when a job fails or data goes stale: Slack, email and webhooks.',
    tips: ['Add a channel first, then attach it to an SLA.'],
    docs: [['Alerts', 'alerts.md']],
  },
  connections: {
    title: 'Connections',
    about: 'Warehouse connections, stored as targets in profiles.yml. Passwords go to the encrypted store.',
    tips: ['Use Test to check a connection before pointing an environment at it.', 'Use a separate target (and database) for each environment.'],
    docs: [['Warehouses', 'warehouses.md'], ['Secrets', 'secrets.md']],
  },
  access: {
    title: 'Access',
    about: 'Who can see and change this project, and in which environment.',
    tips: ['Give people the lowest role that lets them do their work: viewer, developer or admin.'],
  },
  ai: {
    title: 'AI',
    about: 'Connect the AI provider of your team, and say who may use it for what.',
    tips: ['AI is off until you turn it on. While it is off nothing is sent to a provider.', 'A project can use its own provider, or turn AI off for itself, in its Settings.'],
    docs: [['AI with your own provider', 'ai.md']],
  },
  compliance: {
    title: 'Compliance reports',
    about: 'Evidence for an audit: who has access, who changed it, what reached Production, who read data, and where sensitive columns are.',
    tips: ['Pick a report and a period, then download it as CSV or PDF. Every download is written to the audit log.'],
    docs: [['Compliance reports and data retention', 'compliance-retention.md']],
  },
  settings: {
    title: 'Settings',
    about: 'GitHub token, commit identity and project settings.',
    tips: ['A shared GitHub token covers everyone who has not connected their own account.'],
  },
}

// a page without a topic of its own: no tip, and the general documents in the help panel
const GENERAL: Topic = { title: '', about: 'Eltmo builds, runs and documents your dbt project. These guides cover the basics.', tips: [] }

export const topicFor = (pathname: string): [string, Topic] => {
  const m = pathname.match(/^\/p\/\d+\/([^/]+)/) ?? pathname.match(/^\/([^/]+)/)
  const key = m ? m[1] : ''
  return [key, TOPICS[key] ?? GENERAL]
}

const DISMISSED_KEY = 'eltmo:tips-seen'
const OFF_KEY = 'eltmo:tips-off'
const seen = (): string[] => {
  try { return JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]') } catch { return [] }
}

/** A one-time tip at the top of a page, remembered per page in this browser. */
export function PageTip() {
  const { pathname } = useLocation()
  const [key, topic] = topicFor(pathname)
  const [, bump] = useState(0)
  if (pathname === '/welcome' || localStorage.getItem(OFF_KEY) === '1' || seen().includes(key || 'projects') || !topic.tips.length) return null
  const done = () => { localStorage.setItem(DISMISSED_KEY, JSON.stringify([...seen(), key || 'projects'])); bump((n) => n + 1) }
  return (
    <div className="tip" role="note">
      <Icon name="book" size={15} />
      <span><b>{topic.title}:</b> {topic.tips[0]} <button className="link" onClick={() => window.dispatchEvent(new Event('eltmo:help'))}>More help</button></span>
      <button className="ghost" aria-label="Dismiss tip" onClick={done}><Icon name="x" size={13} /></button>
    </div>
  )
}

/** The help panel: this page's topic, docs, shortcuts and the setup guide. */
export function HelpDrawer({ onClose }: { onClose: () => void }) {
  const { pathname } = useLocation()
  const [key, topic] = topicFor(pathname)
  const [off, setOff] = useState(localStorage.getItem(OFF_KEY) === '1')
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const toggleTips = (hide: boolean) => {
    setOff(hide)
    if (hide) localStorage.setItem(OFF_KEY, '1')
    else { localStorage.removeItem(OFF_KEY); localStorage.removeItem(DISMISSED_KEY) }
  }
  const docs = [...(topic.docs ?? []), ...(key === '' ? [] : [['Getting started', 'getting-started.md'] as [string, string], ['Install and first run', 'install.md'] as [string, string]])]
  return (
    <>
      <div className="help-scrim" onClick={onClose} />
      <aside className="help-drawer" role="dialog" aria-label="Help">
        <div className="spread">
          <h2 style={{ margin: 0 }}>Help{topic.title && `: ${topic.title}`}</h2>
          <button className="ghost" aria-label="Close help" onClick={onClose}><Icon name="x" size={15} /></button>
        </div>
        <p>{topic.about}</p>
        {topic.tips.length > 0 && <><h3>Tips</h3><ul>{topic.tips.map((t) => <li key={t}>{t}</li>)}</ul></>}
        {docs.length > 0 && (
          <>
            <h3>Docs</h3>
            <ul>
              {docs.map(([label, file]) => (
                <li key={file}><a href={DOCS_BASE + file} target="_blank" rel="noreferrer">{label} <Icon name="external" size={12} /></a></li>
              ))}
            </ul>
          </>
        )}
        <h3>Shortcuts</h3>
        <ul>
          <li><kbd>⌘K</kbd> / <kbd>Ctrl K</kbd> search the project</li>
          <li><kbd>?</kbd> open this help</li>
        </ul>
        <h3>Getting started</h3>
        <p><Link to="/welcome" onClick={onClose}>Open the setup guide</Link> to connect GitHub, add a project and set up its warehouse and environments.</p>
        <label className="check"><input type="checkbox" checked={off} onChange={(e) => toggleTips(e.target.checked)} /> Hide page tips</label>
      </aside>
    </>
  )
}
