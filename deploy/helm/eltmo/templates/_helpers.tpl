{{/* "eltmo", or "datakiln" for a release from before the rename (legacyNames: true) */}}
{{- define "eltmo.product" -}}
{{- ternary "datakiln" .Chart.Name (default false .Values.legacyNames) -}}
{{- end -}}

{{/* What the app's settings start with, in the pods and in the Secrets */}}
{{- define "eltmo.prefix" -}}
{{- ternary "DATAKILN_" "ELTMO_" (default false .Values.legacyNames) -}}
{{- end -}}

{{/* The prefix of the chart's own labels. Selectors can't change, so older releases keep theirs. */}}
{{- define "eltmo.labelDomain" -}}
{{- ternary "datakiln.io" "eltmo.dev" (default false .Values.legacyNames) -}}
{{- end -}}

{{- define "eltmo.name" -}}
{{- default (include "eltmo.product" .) .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "eltmo.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default (include "eltmo.product" .) .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "eltmo.labels" -}}
helm.sh/chart: {{ printf "%s-%s" (include "eltmo.product" .) .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "eltmo.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "eltmo.selectorLabels" -}}
app.kubernetes.io/name: {{ include "eltmo.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "eltmo.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{- define "eltmo.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "eltmo.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "eltmo.secretName" -}}
{{- default (printf "%s-secrets" (include "eltmo.fullname" .)) .Values.existingSecret -}}
{{- end -}}

{{/* A runner pool with the defaults filled in. Call with (dict "root" $ "pool" .) */}}
{{- define "eltmo.pool" -}}
{{- $p := mergeOverwrite (deepCopy .root.Values.runners.defaults) (deepCopy .pool) -}}
{{- if not $p.name -}}{{- fail "every entry of runners.pools needs a name" -}}{{- end -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $p.name) -}}
{{- fail (printf "runners.pools name %q must be lowercase letters, digits and dashes" $p.name) -}}
{{- end -}}
{{- /* merging skips zero values (replicas: 0, minReplicas: 0): copy those over by hand */ -}}
{{- if hasKey .pool "replicas" -}}{{- $_ := set $p "replicas" .pool.replicas -}}{{- end -}}
{{- if and (kindIs "map" .pool.autoscaling) (hasKey (.pool.autoscaling | default dict) "minReplicas") -}}
{{- $_ := set $p.autoscaling "minReplicas" .pool.autoscaling.minReplicas -}}
{{- end -}}
{{- if not $p.pools -}}{{- $_ := set $p "pools" (list $p.name) -}}{{- end -}}
{{- if not $p.namespace -}}{{- $_ := set $p "namespace" .root.Release.Namespace -}}{{- end -}}
{{- if not (has $p.executor (list "local" "kubernetes")) -}}
{{- fail (printf "runners.pools %s: executor must be local or kubernetes" $p.name) -}}
{{- end -}}
{{- toYaml $p -}}
{{- end -}}

{{/* Every namespace that runs Eltmo pods: the release namespace first. */}}
{{- define "eltmo.namespaces" -}}
{{- $out := list .Release.Namespace -}}
{{- range .Values.runners.pools -}}
{{- $p := include "eltmo.pool" (dict "root" $ "pool" .) | fromYaml -}}
{{- $out = append $out $p.namespace -}}
{{- end -}}
{{- toYaml (dict "items" (uniq $out)) -}}
{{- end -}}

{{/* Namespaces that get the master-key Secret: all but those holding only isolated pools. */}}
{{- define "eltmo.secretNamespaces" -}}
{{- $out := list .Release.Namespace -}}
{{- range .Values.runners.pools -}}
{{- $p := include "eltmo.pool" (dict "root" $ "pool" .) | fromYaml -}}
{{- if not $p.isolation.existingSecret -}}{{- $out = append $out $p.namespace -}}{{- end -}}
{{- end -}}
{{- toYaml (dict "items" (uniq $out)) -}}
{{- end -}}

{{/* The data-folder claim to mount in a namespace. Call with (dict "root" $ "namespace" ns "claim" override) */}}
{{- define "eltmo.claimName" -}}
{{- $root := .root -}}
{{- if .claim -}}
{{- .claim -}}
{{- else if $root.Values.persistence.existingClaim -}}
{{- if ne .namespace $root.Release.Namespace -}}
{{- fail (printf "persistence.existingClaim is in namespace %s; give runner pools in %s their own persistence.existingClaim, or set persistence.nfs" $root.Release.Namespace .namespace) -}}
{{- end -}}
{{- $root.Values.persistence.existingClaim -}}
{{- else if or (eq .namespace $root.Release.Namespace) $root.Values.persistence.nfs.server -}}
{{- printf "%s-data" (include "eltmo.fullname" $root) -}}
{{- else -}}
{{- fail (printf "Runner pools in namespace %s need the shared data folder: set persistence.nfs, or the pool's persistence.existingClaim" .namespace) -}}
{{- end -}}
{{- end -}}

{{/* Environment of every Eltmo container. Call with (dict "root" $ "extra" map "extraEnv" list) */}}
{{- define "eltmo.env" -}}
{{- $root := .root -}}
{{- if .isolatedSecret }}
{{- /* an isolated pool: only its own Secret (ELTMO_DATABASE_URL and ELTMO_POOL_KEY_<POOL>), never the master key */}}
- name: {{ include "eltmo.prefix" $.root }}DATABASE_URL
  valueFrom: { secretKeyRef: { name: {{ .isolatedSecret }}, key: {{ include "eltmo.prefix" $.root }}DATABASE_URL } }
{{- range $pool := .isolatedPools }}
- name: {{ include "eltmo.prefix" $.root }}POOL_KEY_{{ upper (replace "-" "_" $pool) }}
  valueFrom: { secretKeyRef: { name: {{ $.isolatedSecret }}, key: {{ include "eltmo.prefix" $.root }}POOL_KEY_{{ upper (replace "-" "_" $pool) }} } }
{{- end }}
{{- else }}
- name: {{ include "eltmo.prefix" $.root }}SECRET_KEY
  valueFrom: { secretKeyRef: { name: {{ include "eltmo.secretName" $root }}, key: {{ include "eltmo.prefix" $.root }}SECRET_KEY } }
- name: {{ include "eltmo.prefix" $.root }}DATABASE_URL
  valueFrom: { secretKeyRef: { name: {{ include "eltmo.secretName" $root }}, key: {{ include "eltmo.prefix" $.root }}DATABASE_URL } }
- name: {{ include "eltmo.prefix" $.root }}METRICS_TOKEN
  valueFrom: { secretKeyRef: { name: {{ include "eltmo.secretName" $root }}, key: {{ include "eltmo.prefix" $.root }}METRICS_TOKEN, optional: true } }
{{- end }}
{{- range $k, $v := .extra }}
- name: {{ $k }}
  value: {{ $v | toString | quote }}
{{- end }}
{{- with $root.Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- with .extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "eltmo.envFrom" -}}
- configMapRef: { name: {{ include "eltmo.fullname" .root }}-config }
{{- with .root.Values.extraEnvFrom }}
{{ toYaml . }}
{{- end }}
{{- with .extraEnvFrom }}
{{ toYaml . }}
{{- end }}
{{- end -}}
