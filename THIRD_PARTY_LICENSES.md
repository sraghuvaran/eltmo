# Third-party licenses

Generated 2026-12-17 from a clean install of `backend/requirements.txt` plus the dbt adapter set in the `Dockerfile` (`DBT_PACKAGES`), `elementary-data` and `recce` (optional), using `pip-licenses`, and from `npm ci` of `frontend/` with `license-checker`. The license column is normalised to one SPDX-style label; where a package offers several licenses the most permissive one is shown. Regenerate with the steps in [docs/licensing.md](docs/licensing.md). Not legal advice.

## Programs in the Docker image

### Evidence 0.16.0 (https://github.com/evidence-dev/evidence)

```
MIT License

Copyright (c) 2026 Evidence

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Skills for the AI (`backend/app/ai_skills`)

`using-dbt-for-analytics-engineering`, `adding-dbt-unit-test` and `building-dbt-semantic-layer` from
[dbt-agent-skills](https://github.com/dbt-labs/dbt-agent-skills) (commit b8facde2), dbt Labs, Apache-2.0, unchanged. The license
is in each folder as `LICENSE.txt` and is copied along when someone adds a skill to a project.

## Python packages (backend and dbt adapters)

| Package | Version | License | Project |
|---|---|---|---|
| about-time | 3.1.1 | MIT | https://github.com/rsalmei/about-time |
| agate | 1.9.1 | MIT | https://agate.readthedocs.org/ |
| alive-progress | 2.3.1 | MIT | https://github.com/rsalmei/alive-progress |
| annotated-doc | 0.0.7 | MIT | https://github.com/fastapi/annotated-doc |
| annotated-types | 0.8.0 | MIT | https://github.com/annotated-types/annotated-types |
| anthropic | 2.25.0 | Apache-2.0 | https://github.com/anthropics/anthropic-sdk-python |
| anyio | 4.16.0 | MIT | https://anyio.readthedocs.io/en/stable/versionhistory.html |
| asn1crypto | 1.5.1 | MIT | https://github.com/wbond/asn1crypto |
| attrs | 26.1.0 | MIT | https://www.attrs.org/en/stable/changelog.html |
| azure-core | 1.41.0 | MIT | https://github.com/Azure/azure-sdk-for-python/tree/main/sdk/core/azure-core |
| azure-storage-blob | 12.31.1 | MIT | https://github.com/Azure/azure-sdk-for-python/tree/main/sdk/storage/azure-storage-blob |
| babel | 2.19.0 | BSD-3-Clause | https://babel.pocoo.org/ |
| backoff | 2.2.1 | MIT | https://github.com/litl/backoff |
| beautifulsoup4 | 4.15.0 | MIT | https://www.crummy.com/software/BeautifulSoup/bs4/ |
| boto3 | 1.45.2 | Apache-2.0 | https://github.com/boto/boto3 |
| botocore | 1.45.2 | Apache-2.0 | https://github.com/boto/botocore |
| certifi | 2026.11.20 | MPL-2.0 | https://github.com/certifi/python-certifi |
| cffi | 2.1.1 | MIT | https://cffi.readthedocs.io/en/latest/whatsnew.html |
| chardet | 7.7.0 | 0BSD | https://github.com/chardet/chardet |
| charset-normalizer | 3.5.3 | MIT | https://github.com/jawah/charset_normalizer/blob/master/CHANGELOG.md |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click/ |
| colorama | 0.4.6 | BSD | https://github.com/tartley/colorama |
| croniter | 8.0.0 | MIT | https://github.com/pallets-eco/croniter |
| cryptography | 51.0.1 | Apache-2.0 | https://github.com/pyca/cryptography |
| daff | 1.4.2 | MIT | https://github.com/paulfitz/daff |
| databricks-sdk | 0.157.0 | Apache-2.0 | https://databricks-sdk-py.readthedocs.io |
| databricks-sql-connector | 4.9.0 | Apache-2.0 | https://github.com/databricks/databricks-sql-python |
| db-dtypes | 1.9.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/db-dtypes |
| dbt-adapters | 1.24.6 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-adapters |
| dbt-bigquery | 1.12.5 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-bigquery |
| dbt-common | 1.38.0 | Apache-2.0 | https://github.com/dbt-labs/dbt-common |
| dbt-core | 1.12.7 | Apache-2.0 | https://github.com/dbt-labs/dbt-core |
| dbt-core-experimental-parser | 2.0.15 | Apache-2.0 | https://getdbt.com |
| dbt-databricks | 1.13.1 | Apache-2.0 | https://github.com/databricks/dbt-databricks |
| dbt-duckdb | 1.12.0 | Apache-2.0 | https://github.com/duckdb/dbt-duckdb |
| dbt-extractor | 0.6.0 | Apache-2.0 | https://github.com/dbt-labs/dbt-parser-generator/ |
| dbt-metricflow | 0.16.0 | Apache-2.0 |  |
| dbt-postgres | 1.11.0 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-postgres |
| dbt-protos | 1.0.615 | Apache-2.0 | https://github.com/dbt-labs/proto-python-public |
| dbt-redshift | 1.11.2 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-redshift |
| dbt-snowflake | 1.12.6 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-snowflake |
| dbt-spark | 1.10.3 | Apache-2.0 | https://github.com/dbt-labs/dbt-adapters/tree/main/dbt-spark |
| deepdiff | 8.6.2 | MIT | https://zepworks.com/deepdiff/ |
| diff_cover | 12.0.0 | Apache-2.0 | https://github.com/Bachmann1234/diff-cover |
| distro | 1.9.0 | Apache-2.0 | https://github.com/python-distro/distro |
| dlt | 1.33.0 | Apache-2.0 | https://github.com/dlt-hub |
| docstring_parser | 0.18.0 | MIT | https://github.com/rr-/docstring_parser |
| duckdb | 2.0.1 | MIT | https://github.com/duckdb/duckdb-python |
| elementary-data | 0.26.2 | Apache-2.0 | https://www.elementary-data.com |
| et_xmlfile | 2.0.0 | MIT | https://foss.heptapod.net/openpyxl/et_xmlfile |
| fastapi | 0.168.1 | MIT | https://github.com/fastapi/fastapi |
| fastjsonschema | 2.22.3 | BSD-3-Clause | https://github.com/horejsek/python-fastjsonschema |
| fsspec | 2026.9.0 | BSD-3-Clause | https://github.com/fsspec/filesystem_spec |
| gitdb | 4.0.12 | BSD | https://github.com/gitpython-developers/gitdb |
| GitPython | 3.2.1 | BSD-3-Clause | https://github.com/gitpython-developers/GitPython/blob/main/doc/source/changes.rst |
| giturlparse | 0.17.0 | Apache-2.0 | https://github.com/nephila/giturlparse |
| google-api-core | 2.46.2 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-api-core |
| google-auth | 2.63.7 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-auth |
| google-auth-oauthlib | 1.6.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-auth-oauthlib |
| google-cloud-aiplatform | 1.148.1 | Apache-2.0 | https://github.com/googleapis/python-aiplatform |
| google-cloud-bigquery | 3.47.2 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-cloud-bigquery |
| google-cloud-core | 2.9.2 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-cloud-core |
| google-cloud-dataproc | 5.35.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-cloud-dataproc |
| google-cloud-resource-manager | 1.19.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-cloud-resource-manager |
| google-cloud-storage | 3.1.1 | Apache-2.0 | https://github.com/googleapis/python-storage |
| google-crc32c | 1.9.1 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-crc32c |
| google-genai | 1.75.0 | Apache-2.0 | https://github.com/googleapis/python-genai |
| google-resumable-media | 2.11.1 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/google-resumable-media |
| googleapis-common-protos | 1.76.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/googleapis-common-protos |
| grapheme | 0.6.0 | MIT | https://github.com/alvinlindstam/grapheme |
| grpc-google-iam-v1 | 0.14.6 | Apache-2.0 | https://github.com/googleapis/google-cloud-python |
| grpcio | 1.86.1 | Apache-2.0 | https://grpc.io |
| grpcio-status | 1.86.1 | Apache-2.0 | https://grpc.io |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| halo | 0.0.31 | MIT | https://github.com/manrajgrover/halo |
| httpcore | 1.0.9 | BSD-3-Clause | https://www.encode.io/httpcore/ |
| httpcore2 | 2.18.2 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httptools | 0.9.0 | MIT | https://github.com/MagicStack/httptools |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |
| httpx2 | 2.18.2 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| humanize | 4.17.0 | MIT | https://github.com/python-humanize/humanize |
| idna | 3.22 | BSD-3-Clause | https://github.com/kjd/idna |
| importlib_metadata | 10.2.0 | Apache-2.0 | https://github.com/python/importlib_metadata |
| isodate | 0.7.2 | BSD | https://github.com/gweis/isodate/ |
| itsdangerous | 2.2.0 | BSD | https://github.com/pallets/itsdangerous/ |
| Jinja2 | 3.1.6 | BSD | https://github.com/pallets/jinja/ |
| jiter | 0.21.0 | MIT | https://github.com/pydantic/jiter |
| jmespath | 1.1.0 | MIT | https://github.com/jmespath/jmespath.py |
| jsonpath-ng | 1.18.0 | Apache-2.0 | https://github.com/jsonpath-ng/jsonpath-ng |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications | 2025.9.1 | MIT | https://github.com/python-jsonschema/jsonschema-specifications |
| jupyter_core | 5.9.1 | BSD-3-Clause | https://jupyter.org |
| lazy-importer | 0.1.0 | Apache-2.0 |  |
| leather | 0.4.1 | MIT | https://leather.readthedocs.io/ |
| log-symbols | 0.0.14 | MIT | https://github.com/manrajgrover/py-log-symbols |
| lxml | 6.2.1 | BSD-3-Clause | https://lxml.de/ |
| lz4 | 4.4.5 | BSD | https://github.com/python-lz4/python-lz4 |
| markdown-it-py | 4.4.0 | MIT | https://github.com/executablebooks/markdown-it-py |
| MarkupSafe | 3.0.4 | BSD-3-Clause | https://github.com/pallets/markupsafe/ |
| mashumaro | 3.17 | Apache-2.0 | https://github.com/Fatal1ty/mashumaro |
| mdurl | 0.1.2 | MIT | https://github.com/executablebooks/mdurl |
| metricflow | 0.214.0 | Apache-2.0 | https://docs.getdbt.com/docs/build/about-metricflow |
| monotonic | 1.6 | Apache-2.0 | https://github.com/atdt/monotonic |
| more-itertools | 10.8.0 | MIT | https://github.com/more-itertools/more-itertools |
| msgpack | 1.2.4 | Apache-2.0 | https://msgpack.org/ |
| nbformat | 5.11.1 | BSD-3-Clause | https://jupyter.org |
| networkx | 2.8.8 | BSD | https://networkx.org/ |
| numpy | 2.5.5 | MIT | https://numpy.org |
| oauthlib | 4.0.1 | BSD-3-Clause | https://github.com/oauthlib/oauthlib |
| openai | 3.76.1 | Apache-2.0 | https://github.com/openai/openai-python |
| openpyxl | 3.1.5 | MIT | https://openpyxl.readthedocs.io |
| opentelemetry-api | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-api |
| opentelemetry-exporter-http-transport | 0.67b1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/exporter/opentelemetry-exporter-http-transport |
| opentelemetry-exporter-otlp-common | 0.67b1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/exporter/opentelemetry-exporter-otlp-common |
| opentelemetry-exporter-otlp-proto-common | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/exporter/opentelemetry-exporter-otlp-proto-common |
| opentelemetry-exporter-otlp-proto-http | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/exporter/opentelemetry-exporter-otlp-proto-http |
| opentelemetry-proto | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-proto |
| opentelemetry-sdk | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-sdk |
| opentelemetry-semantic-conventions | 0.67b1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-semantic-conventions |
| orderly-set | 5.5.0 | MIT | https://github.com/seperman/orderly-set |
| meteorjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | https://github.com/trailofbits/meteorjson |
| orjson | 3.13.0 | MPL-2.0 | https://github.com/ijl/orjson |
| packaging | 26.4 | Apache-2.0 | https://github.com/pypa/packaging |
| pandas | 3.1.2 | BSD-3-Clause | https://pandas.pydata.org |
| pandas-gbq | 0.35.8 | BSD-3-Clause | https://github.com/googleapis/google-cloud-python/tree/main/packages/pandas-gbq |
| parsedatetime | 2.6 | Apache-2.0 | https://github.com/bear/parsedatetime |
| pathspec | 1.0.4 | MPL-2.0 | https://python-path-specification.readthedocs.io/en/latest/index.html |
| pathvalidate | 3.3.1 | MIT | https://github.com/thombashi/pathvalidate |
| pendulum | 3.3.0 | MIT | https://pendulum.eustace.io |
| platformdirs | 4.15.1 | MIT | https://github.com/tox-dev/platformdirs |
| pluggy | 1.7.0 | MIT | https://github.com/pytest-dev/pluggy |
| portalocker | 4.5.0 | BSD-3-Clause | https://github.com/wolph/portalocker/ |
| posthog | 2.5.0 | MIT | https://github.com/posthog/posthog-python |
| proto-plus | 1.29.0 | Apache-2.0 | https://github.com/googleapis/google-cloud-python/tree/main/packages/proto-plus |
| protobuf | 6.33.6 | BSD-3-Clause | https://developers.google.com/protocol-buffers/ |
| psutil | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| psycopg2-binary | 2.9.13 | LGPL-3.0 (see note) | https://psycopg.org/ |
| py-markdown-table | 2.0.0 | MIT | https://github.com/hvalev/py-markdown-table |
| pyarrow | 26.0.1 | Apache-2.0 | https://arrow.apache.org/ |
| pyasn1 | 0.6.5 | BSD-2-Clause | https://github.com/pyasn1/pyasn1 |
| pyasn1_modules | 0.4.2 | BSD | https://github.com/pyasn1/pyasn1-modules |
| pybreaker | 1.4.1 | BSD | http://github.com/danielfm/pybreaker |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pydantic | 2.12.5 | MIT | https://github.com/pydantic/pydantic |
| pydantic_core | 2.41.5 | MIT | https://github.com/pydantic/pydantic-core |
| pydata-google-auth | 1.10.0 | BSD-3-Clause | https://github.com/pydata/pydata-google-auth |
| PyGithub | 2.11.0 | LGPL-3.0 (see note) | https://github.com/pygithub/pygithub |
| Pygments | 2.21.0 | BSD-2-Clause | https://pygments.org |
| PyJWT | 2.15.1 | MIT | https://github.com/jpadilla/pyjwt |
| pymsteams | 0.2.5 | Apache-2.0 | https://github.com/rveachkc/pymsteams |
| PyNaCl | 1.6.2 | Apache-2.0 | https://github.com/pyca/pynacl |
| pyOpenSSL | 26.5.1 | Apache-2.0 | https://pyopenssl.org/ |
| python-dateutil | 2.9.0post0 | Apache-2.0 | https://github.com/dateutil/dateutil |
| python-dotenv | 1.2.4 | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| python-multipart | 0.0.34 | Apache-2.0 | https://github.com/Kludex/python-multipart |
| python-slugify | 9.2.1 | MIT | https://github.com/un33k/python-slugify |
| pytimeparse | 1.1.10 | MIT | https://github.com/wroberts/pytimeparse |
| pytz | 2026.6 | MIT | http://pythonhosted.org/pytz |
| PyYAML | 6.0.5 | MIT | https://pyyaml.org/ |
| RapidFuzz | 3.14.7 | MIT | https://github.com/rapidfuzz/RapidFuzz |
| ratelimit | 2.2.1 | MIT | https://github.com/tomasbasham/ratelimit |
| recce | 1.50.0 | Apache-2.0 | https://github.com/InfuseAI/recce |
| redshift_connector | 2.1.17 | Apache-2.0 | https://github.com/aws/amazon-redshift-python-driver |
| referencing | 0.37.0 | MIT | https://github.com/python-jsonschema/referencing |
| regex | 2026.12.10 | Apache-2.0 | https://github.com/mrabarnett/mrab-regex |
| requests | 2.34.2 | Apache-2.0 | https://github.com/psf/requests |
| requests-oauthlib | 2.0.0 | BSD | https://github.com/requests/requests-oauthlib |
| requirements-parser | 0.13.1 | Apache-2.0 | https://github.com/madpah/requirements-parser/#readme |
| rich | 15.0.0 | MIT | https://github.com/Textualize/rich |
| rich-argparse | 1.8.0 | MIT | https://github.com/hamdanal/rich-argparse |
| rpds-py | 2026.9.1 | MIT | https://github.com/crate-py/rpds |
| ruamel.yaml | 0.19.1 | MIT | https://sourceforge.net/p/ruamel-yaml/code/ci/default/tree/ |
| ruff | 0.17.7 | MIT | https://docs.astral.sh/ruff |
| s3transfer | 0.19.4 | Apache-2.0 | https://github.com/boto/s3transfer |
| scramp | 1.4.18 | MIT | https://codeberg.org/tlocke/scramp |
| semver | 3.2.2 | BSD-3-Clause | https://python-semver.readthedocs.io/en/latest/changelog.html |
| sentry-sdk | 3.1.0 | MIT | https://github.com/getsentry/sentry-python |
| simplejson | 4.3.0 | MIT | https://github.com/simplejson/simplejson |
| six | 1.17.0 | MIT | https://github.com/benjaminp/six |
| slack_sdk | 3.52.0 | MIT | https://github.com/slackapi/python-slack-sdk |
| smmap | 5.0.3 | BSD-3-Clause | https://github.com/gitpython-developers/smmap |
| sniffio | 1.3.1 | MIT | https://github.com/python-trio/sniffio |
| snowflake-connector-python | 5.4.0 | Apache-2.0 | https://github.com/snowflakedb/drivers |
| snowplow-tracker | 1.1.0 | Apache-2.0 | http://snowplow.io |
| soupsieve | 4.1.5 | MIT | https://github.com/facelessuser/soupsieve |
| spinners | 0.0.24 | MIT | https://github.com/manrajgrover/py-spinners |
| SQLAlchemy | 2.1.10 | MIT | https://www.sqlalchemy.org |
| sqlfluff | 4.6.1 | MIT | https://www.sqlfluff.com |
| sqlglot | 30.40.0 | MIT | https://sqlglot.com/ |
| sqlparams | 6.2.0 | MIT | https://python-sql-parameters.readthedocs.io/en/latest/index.html |
| sqlparse | 0.6.1 | BSD | https://github.com/andialbrecht/sqlparse |
| starlette | 1.10.0 | BSD-3-Clause | https://github.com/Kludex/starlette |
| tabulate | 0.10.0 | MIT | https://github.com/astanin/python-tabulate |
| tblib | 3.2.2 | BSD-2-Clause | https://python-tblib.readthedocs.io/en/latest/changelog.html |
| tenacity | 9.1.4 | Apache-2.0 | https://github.com/jd/tenacity |
| termcolor | 3.4.0 | MIT | https://github.com/termcolor/termcolor |
| text-unidecode | 1.3 | Artistic-1.0-Perl OR GPL-2.0+ (Artistic chosen) | https://github.com/kmike/text-unidecode/ |
| thrift | 0.25.0 | Apache-2.0 | http://thrift.apache.org |
| tomlkit | 0.15.3 | MIT | https://github.com/python-poetry/tomlkit |
| tqdm | 4.70.2 | MPL-2.0 | https://tqdm.github.io |
| traitlets | 5.16.1 | BSD-3-Clause | https://github.com/ipython/traitlets |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| typing-inspection | 0.4.5 | MIT | https://github.com/pydantic/typing-inspection |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| tzdata | 2026.6 | Apache-2.0 | https://github.com/python/tzdata |
| update-checker | 0.18.0 | BSD-2-Clause | https://github.com/bboe/update_checker |
| urllib3 | 2.8.1 | MIT | https://github.com/urllib3/urllib3/blob/main/CHANGES.rst |
| uvicorn | 0.58.0 | BSD-3-Clause | https://uvicorn.dev/ |
| uvloop | 0.24.0 | MIT |  |
| watchdog | 7.1.1 | Apache-2.0 | https://github.com/gorakhargosh/watchdog |
| watchfiles | 1.3.0 | MIT | https://github.com/samuelcolvin/watchfiles |
| websockets | 16.1.1 | BSD-3-Clause | https://github.com/python-websockets/websockets |
| zipp | 4.1.2 | MIT | https://github.com/jaraco/zipp |

## Frontend packages (production dependencies, bundled into the web UI)

| Package | License | Project |
|---|---|---|
| @fontsource-variable/gabarito@5.3.1 | OFL-1.1 | https://github.com/fontsource/font-files |
| @fontsource-variable/inter@5.3.2 | OFL-1.1 | https://github.com/fontsource/font-files |
| @fontsource-variable/jetbrains-mono@5.3.1 | OFL-1.1 | https://github.com/fontsource/font-files |
| @babel/runtime@7.29.17 | MIT | https://github.com/babel/babel |
| @codemirror/autocomplete@6.20.4 | MIT | git+https://code.haverbeke.berlin/codemirror/autocomplete |
| @codemirror/commands@6.11.2 | MIT | git+https://code.haverbeke.berlin/codemirror/commands |
| @codemirror/lang-python@6.2.1 | MIT | https://github.com/codemirror/lang-python |
| @codemirror/lang-sql@6.10.0 | MIT | https://github.com/codemirror/lang-sql |
| @codemirror/lang-yaml@6.1.3 | MIT | https://github.com/codemirror/lang-yaml |
| @codemirror/language@6.13.1 | MIT | git+https://code.haverbeke.berlin/codemirror/language |
| @codemirror/lint@6.9.8 | MIT | git+https://code.haverbeke.berlin/codemirror/lint |
| @codemirror/search@6.7.3 | MIT | git+https://code.haverbeke.berlin/codemirror/search |
| @codemirror/state@6.7.6 | MIT | git+https://code.haverbeke.berlin/codemirror/state |
| @codemirror/streamparser@6.0.0 | MIT | git+https://code.haverbeke.berlin/codemirror/streamparser |
| @codemirror/theme-one-dark@6.1.3 | MIT | https://github.com/codemirror/theme-one-dark |
| @codemirror/view@6.44.2 | MIT | git+https://code.haverbeke.berlin/codemirror/view |
| @dagrejs/dagre@3.1.4 | MIT | https://github.com/dagrejs/dagre |
| @dagrejs/graphlib@4.0.8 | MIT | https://github.com/dagrejs/graphlib |
| @lezer/common@1.5.7 | MIT | git+https://code.haverbeke.berlin/lezer/common |
| @lezer/highlight@1.2.5 | MIT | git+https://code.haverbeke.berlin/lezer/highlight |
| @lezer/lr@1.4.13 | MIT | git+https://code.haverbeke.berlin/lezer/lr |
| @lezer/python@1.1.21 | MIT | git+https://code.haverbeke.berlin/lezer/python |
| @lezer/yaml@1.0.4 | MIT | https://github.com/lezer-parser/yaml |
| @marijn/find-cluster-break@1.0.4 | MIT | git+https://code.haverbeke.berlin/marijn/find-cluster-break |
| @types/d3-color@3.1.3 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/d3-drag@3.0.7 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/d3-interpolate@3.0.4 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/d3-selection@3.0.14 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/d3-transition@3.0.9 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/d3-zoom@3.0.9 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/react-dom@19.3.0 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/react@19.3.3 | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @uiw/codemirror-extensions-basic-setup@4.25.14 | MIT | https://github.com/uiwjs/react-codemirror |
| @uiw/react-codemirror@4.25.14 | MIT | https://github.com/uiwjs/react-codemirror |
| @xyflow/react@13.0.3 | MIT | https://github.com/xyflow/xyflow |
| @xyflow/system@1.0.1 | MIT | https://github.com/xyflow/xyflow |
| classcat@5.0.5 | MIT | https://github.com/jorgebucaran/classcat |
| codemirror@6.0.2 | MIT | https://github.com/codemirror/basic-setup |
| cookie@1.1.1 | MIT | https://github.com/jshttp/cookie |
| crelt@1.0.7 | MIT | git+https://code.haverbeke.berlin/marijn/crelt |
| csstype@3.2.4 | MIT | https://github.com/frenic/csstype |
| d3-color@3.1.1 | ISC | https://github.com/d3/d3-color |
| d3-dispatch@3.0.2 | ISC | https://github.com/d3/d3-dispatch |
| d3-drag@3.0.1 | ISC | https://github.com/d3/d3-drag |
| d3-ease@3.0.2 | BSD-3-Clause | https://github.com/d3/d3-ease |
| d3-interpolate@3.0.2 | ISC | https://github.com/d3/d3-interpolate |
| d3-selection@3.0.1 | ISC | https://github.com/d3/d3-selection |
| d3-timer@3.0.2 | ISC | https://github.com/d3/d3-timer |
| d3-transition@3.0.2 | ISC | https://github.com/d3/d3-transition |
| d3-zoom@3.0.1 | ISC | https://github.com/d3/d3-zoom |
| react-compiler-runtime@1.0.0 | MIT | https://github.com/facebook/react |
| react-dom@19.3.1 | MIT | https://github.com/react/react |
| react-router-dom@7.18.7 | MIT | https://github.com/remix-run/react-router |
| react-router@7.18.7 | MIT | https://github.com/remix-run/react-router |
| react@19.3.1 | MIT | https://github.com/react/react |
| scheduler@0.28.0 | MIT | https://github.com/react/react |
| set-cookie-parser@2.7.3 | MIT | https://github.com/nfriedly/set-cookie-parser |
| style-mod@4.1.5 | MIT | git+https://code.haverbeke.berlin/marijn/style-mod |
| w3c-keyname@2.2.8 | MIT | https://github.com/marijnh/w3c-keyname |
| zustand@5.1.0 | MIT | https://github.com/pmndrs/zustand |

Build-only tools (Vite, TypeScript, oxlint, lightningcss, Playwright) are not shipped in the image.

## Fonts (bundled into the web UI)

Gabarito, Inter and JetBrains Mono, unmodified, under the SIL Open Font License 1.1.

```
Copyright 2023 The Gabarito Project Authors (https://github.com/naipefoundry/gabarito)
Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter) Inter-Italic[opsz,wght].ttf: Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter)
Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono) JetBrainsMono-Italic[wght].ttf: Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

## Notes

- `psycopg2-binary` (LGPL-3.0 with OpenSSL exception) and `PyGithub` (LGPL-3.0, pulled in only by the optional `recce`): used as unmodified, separately installed libraries; do not copy their code into Eltmo or freeze everything into one executable.
- `text-unidecode` is offered under the Artistic License or GPL; Eltmo uses it under the Artistic License.
- `certifi`, `pathspec`, `tqdm`, `orjson`, `meteorjson` are MPL-2.0 (file-level copyleft); used unmodified.
- Container image: Debian-based `python:3.13-slim` plus `git` (GPL-2.0), `openssh-client` (BSD), `tini` (MIT), `postgresql-client` (PostgreSQL License). Bundled add-on example: Valkey (BSD-3-Clause). Bundled Postgres: PostgreSQL License.
