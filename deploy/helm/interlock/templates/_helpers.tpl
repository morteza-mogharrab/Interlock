{{/* Names and labels */}}
{{- define "interlock.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 40 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "interlock.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/* selector labels for one component: include "interlock.selector" (list . "gateway") */}}
{{- define "interlock.selector" -}}
{{- $ := index . 0 -}}
app.kubernetes.io/name: {{ $.Chart.Name }}
app.kubernetes.io/instance: {{ $.Release.Name }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{- define "interlock.tag" -}}
{{- .Values.image.tag | default .Chart.AppVersion -}}
{{- end -}}
{{- define "interlock.image" -}}
{{- printf "%s:%s" .Values.image.repository (include "interlock.tag" .) -}}
{{- end -}}

{{- define "interlock.secretName" -}}
{{- if .Values.secrets.create -}}
{{- printf "%s-secrets" (include "interlock.fullname" .) -}}
{{- else -}}
{{- required "Set secrets.existingSecret, or secrets.create=true for an evaluation install" .Values.secrets.existingSecret -}}
{{- end -}}
{{- end -}}

{{- define "interlock.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- .Values.serviceAccount.name | default (include "interlock.fullname" .) -}}
{{- else -}}
{{- .Values.serviceAccount.name | default "default" -}}
{{- end -}}
{{- end -}}

{{- define "interlock.databaseUrl" -}}
{{- if .Values.postgres.enabled -}}
{{- printf "postgresql+psycopg://interlock@%s-postgres:5432/interlock" (include "interlock.fullname" .) -}}
{{- else -}}
{{- required "Set database.url (postgresql+psycopg://USER@HOST:5432/DB), or postgres.enabled=true for evaluation" .Values.database.url -}}
{{- end -}}
{{- end -}}

{{- define "interlock.temporalAddress" -}}
{{- if .Values.temporal.dev.enabled -}}
{{- printf "%s-temporal:7233" (include "interlock.fullname" .) -}}
{{- else -}}
{{- required "Set temporal.address, or temporal.dev.enabled=true for evaluation" .Values.temporal.address -}}
{{- end -}}
{{- end -}}

{{/* A secret env var, optional or required */}}
{{- define "interlock.secretEnv" -}}
- name: {{ index . 1 }}
  valueFrom:
    secretKeyRef:
      name: {{ include "interlock.secretName" (index . 0) }}
      key: {{ index . 2 }}
      {{- if gt (len .) 3 }}
      optional: true
      {{- end }}
{{- end -}}

{{/* Environment shared by the control plane, gateway, migrations and anchor job */}}
{{- define "interlock.serviceEnv" -}}
- name: INTERLOCK_ENVIRONMENT
  value: {{ ternary "trial" "production" .Values.trialMode }}
- name: INTERLOCK_DATABASE_URL
  value: {{ include "interlock.databaseUrl" . | quote }}
{{ include "interlock.secretEnv" (list . "INTERLOCK_DATABASE_PASSWORD" "database-password") }}
- name: INTERLOCK_POLICY_DIR
  value: /app/policies
- name: INTERLOCK_SEED_TOOL_SERVERS
  value: {{ include "interlock.seedToolServers" . | quote }}
- name: INTERLOCK_SEED_DEMO
  value: {{ .Values.trialMode | quote }}
- name: INTERLOCK_TOOL_MANIFEST_TOFU
  value: {{ .Values.trialMode | quote }}
- name: INTERLOCK_BOOTSTRAP_ADMIN
  value: {{ .Values.auth.bootstrapAdmin | quote }}
- name: INTERLOCK_JWKS_URL
  value: {{ printf "http://%s-control-plane:8000/.well-known/jwks.json" (include "interlock.fullname" .) | quote }}
- name: INTERLOCK_SIGNING_BACKEND
  value: {{ .Values.signing.backend | quote }}
- name: INTERLOCK_KMS_KEY_IDS
  value: {{ .Values.signing.kmsKeyIds | quote }}
- name: INTERLOCK_AWS_REGION
  value: {{ .Values.signing.awsRegion | quote }}
- name: INTERLOCK_ANCHOR_BACKEND
  value: {{ .Values.anchors.backend | quote }}
- name: INTERLOCK_ANCHOR_DIR
  value: /app/.anchors
- name: INTERLOCK_ANCHOR_S3_BUCKET
  value: {{ .Values.anchors.s3Bucket | quote }}
- name: INTERLOCK_ANCHOR_S3_PREFIX
  value: {{ .Values.anchors.s3Prefix | quote }}
- name: INTERLOCK_ANCHOR_RETENTION_DAYS
  value: {{ .Values.anchors.retentionDays | quote }}
- name: INTERLOCK_RATE_LIMIT_BACKEND
  value: {{ .Values.rateLimit.backend | quote }}
- name: INTERLOCK_OIDC_ISSUER
  value: {{ .Values.auth.oidc.issuer | quote }}
- name: INTERLOCK_OIDC_JWKS_URL
  value: {{ .Values.auth.oidc.jwksUrl | quote }}
- name: INTERLOCK_OIDC_AUDIENCE
  value: {{ .Values.auth.oidc.audience | quote }}
- name: INTERLOCK_CORS_ORIGINS
  value: {{ .Values.publicUrl | quote }}
- name: INTERLOCK_CONSOLE_URL
  value: {{ .Values.publicUrl | quote }}
- name: INTERLOCK_MODEL_PROVIDER
  value: {{ .Values.model.provider | quote }}
- name: INTERLOCK_NOTIFY_MODE
  value: {{ .Values.notifications.mode | quote }}
- name: INTERLOCK_NOTIFY_WEBHOOK_URL
  value: {{ .Values.notifications.webhookUrl | quote }}
- name: INTERLOCK_NOTIFY_OUTBOX_DIR
  value: /app/.notifications
{{- if .Values.trialMode }}
{{ include "interlock.secretEnv" (list . "INTERLOCK_DEV_API_KEYS" "dev-api-keys") }}
{{- end }}
{{- if .Values.otel.endpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ .Values.otel.endpoint | quote }}
- name: OTEL_SERVICE_NAME
  value: interlock
{{- else }}
- name: OTEL_SDK_DISABLED
  value: "true"
{{- end }}
{{- end -}}

{{/* Temporal connection: control plane and worker */}}
{{- define "interlock.temporalEnv" -}}
- name: INTERLOCK_TEMPORAL_ADDRESS
  value: {{ include "interlock.temporalAddress" . | quote }}
- name: INTERLOCK_TEMPORAL_NAMESPACE
  value: {{ .Values.temporal.namespace | quote }}
- name: INTERLOCK_TEMPORAL_TLS
  value: {{ .Values.temporal.tls | quote }}
{{ include "interlock.secretEnv" (list . "INTERLOCK_TEMPORAL_API_KEY" "temporal-api-key" "optional") }}
{{ include "interlock.secretEnv" (list . "INTERLOCK_WORKER_API_KEY" "worker-api-key") }}
{{ include "interlock.secretEnv" (list . "INTERLOCK_TEMPORAL_PAYLOAD_KEY" "temporal-payload-key") }}
{{- end -}}

{{- define "interlock.seedToolServers" -}}
{{- $root := . -}}
{{- $out := list -}}
{{- range $name := list "documents" "email" "sql" "changes" "code" -}}
{{- $t := index $root.Values.tools $name -}}
{{- if $t.enabled -}}
{{- $out = append $out (printf "%s=http://%s-tool-%s:%v/mcp" $name (include "interlock.fullname" $root) $name $t.port) -}}
{{- end -}}
{{- end -}}
{{- join "," $out -}}
{{- end -}}

{{/* Writable scratch: /tmp and the app's outbox, anchor and notification directories */}}
{{- define "interlock.scratchMounts" -}}
- { name: tmp, mountPath: /tmp }
- { name: scratch, mountPath: /app/.outbox, subPath: outbox }
- { name: scratch, mountPath: /app/.anchors, subPath: anchors }
- { name: scratch, mountPath: /app/.notifications, subPath: notifications }
{{- end -}}
{{- define "interlock.scratchVolumes" -}}
- { name: tmp, emptyDir: { medium: Memory, sizeLimit: 64Mi } }
- { name: scratch, emptyDir: { sizeLimit: 256Mi } }
{{- end -}}

{{- define "interlock.podSecurity" -}}
securityContext:
  {{- toYaml .Values.podSecurityContext | nindent 2 }}
  runAsUser: 10001
  runAsGroup: 10001
  fsGroup: 10001
{{- end -}}

{{/* A secret value: the one given, else the one already installed, else a generated one */}}
{{- define "interlock.keep" -}}
{{- $old := index . 0 -}}{{- $key := index . 1 -}}{{- $given := index . 2 -}}{{- $gen := index . 3 -}}
{{- if $given -}}{{ $given | b64enc }}{{- else if hasKey $old $key -}}{{ index $old $key }}{{- else -}}{{ $gen | b64enc }}{{- end -}}
{{- end -}}
