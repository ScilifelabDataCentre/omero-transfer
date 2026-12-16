// Kubernetes manifests for the web app, rendered by an Argo CD Application in
// ddls-k8s-gitops. That repo also provides, per namespace, the ConfigMap
// <app>-config and the Secret <app>-secrets (see docs/web-app.md).
function(
  app,
  hostname,
  subPath,
  gateway,
  imageTag,
  gatewaySection='https',
  image='ghcr.io/scilifelabdatacentre/omero-transfer',
  storageClass='cinder-nova',
  archiveSize='500Gi',
  databaseSize='5Gi',
  workerTerminationGracePeriodSeconds=173100,
)
  assert !std.startsWith(subPath, '/') && !std.endsWith(subPath, '/') :
         'subPath is a bare path segment such as "transfer"';

  local name(part) = '%s-%s' % [app, part];
  local appImage = '%s:%s' % [image, imageTag];

  // Argo CD sync waves. Each claim shares a wave with the pods that use it:
  // cinder-nova binds on first use, and a Pending claim never turns healthy.
  local wave(n) = { 'argocd.argoproj.io/sync-wave': std.toString(n) };
  local backing = 0;
  local migrations = 1;
  local apps = 2;

  local claim(part, size, syncWave) = {
    apiVersion: 'v1',
    kind: 'PersistentVolumeClaim',
    metadata: { name: name(part), annotations: wave(syncWave) },
    spec: {
      storageClassName: storageClass,
      accessModes: ['ReadWriteOnce'],
      resources: { requests: { storage: size } },
    },
  };

  local service(part, port, syncWave) = {
    apiVersion: 'v1',
    kind: 'Service',
    metadata: { name: name(part), annotations: wave(syncWave) },
    spec: {
      selector: { app: name(part) },
      ports: [{ port: port, targetPort: port }],
    },
  };

  local deployment(part, podSpec, syncWave, podLabels={}) = {
    apiVersion: 'apps/v1',
    kind: 'Deployment',
    metadata: { name: name(part), annotations: wave(syncWave) },
    spec: {
      replicas: 1,
      revisionHistoryLimit: 3,
      // The old pod lets go of its ReadWriteOnce volume before the new one starts.
      strategy: { type: 'Recreate' },
      selector: { matchLabels: { app: name(part) } },
      template: {
        metadata: { labels: { app: name(part) } + podLabels },
        spec: podSpec,
      },
    },
  };

  local appContainer = {
    image: appImage,
    envFrom: [
      { configMapRef: { name: name('config') } },
      { secretRef: { name: name('secrets') } },
    ],
    env: [
      { name: 'DJANGO_SCRIPT_NAME', value: '/' + subPath },
      { name: 'REDIS_URL', value: 'redis://%s:6379/0' % name('redis') },
      { name: 'TRANSFER_ARCHIVE_ROOT', value: '/archives' },
    ],
    securityContext: { allowPrivilegeEscalation: false },
  };

  local runAsApp = {
    runAsNonRoot: true,
    runAsUser: 1000,
    runAsGroup: 1000,
    fsGroup: 1000,
    fsGroupChangePolicy: 'OnRootMismatch',
  };

  // web, worker and scheduler all read and write the one archives volume.
  local archiveLabel = { archives: app };
  local archiveUser(part, container, podSpec={}) = deployment(part, {
    securityContext: runAsApp,
    affinity: {
      podAffinity: {
        requiredDuringSchedulingIgnoredDuringExecution: [{
          labelSelector: { matchLabels: archiveLabel },
          topologyKey: 'kubernetes.io/hostname',
        }],
      },
    },
    containers: [appContainer {
      name: part,
      volumeMounts: [{ name: 'archives', mountPath: '/archives' }],
    } + container],
    volumes: [{ name: 'archives', persistentVolumeClaim: { claimName: name('archives') } }],
  } + podSpec, apps, archiveLabel);

  local tcpProbe(port) = { tcpSocket: { port: port }, periodSeconds: 10 };

  [
    claim('archives', archiveSize, apps),

    archiveUser('web', {
      ports: [{ containerPort: 8000, name: 'http' }],
      readinessProbe: {
        httpGet: { path: '/healthz', port: 8000 },
        periodSeconds: 10,
        timeoutSeconds: 5,
      },
      livenessProbe: {
        httpGet: { path: '/healthz', port: 8000 },
        periodSeconds: 30,
        timeoutSeconds: 5,
        failureThreshold: 3,
      },
      resources: { requests: { cpu: '100m', memory: '512Mi' } },
    }),
    service('web', 8000, apps),

    // One worker process runs one transfer: this is the concurrency limit.
    archiveUser('worker', {
      command: ['python', 'manage.py', 'rqworker', 'transfers'],
      // unpack runs the Java importer.
      resources: { requests: { cpu: '500m', memory: '2Gi' } },
    }, {
      terminationGracePeriodSeconds: workerTerminationGracePeriodSeconds,
    }) + {
      // Recreate starts the new pod only after the old one exits, which the
      // default 10-minute deadline would report as a failed rollout.
      spec+: { progressDeadlineSeconds: workerTerminationGracePeriodSeconds + 600 },
    },

    archiveUser('scheduler', {
      command: ['python', 'manage.py', 'maintain'],
      // Also fails while no worker listens, e.g. during a worker restart.
      livenessProbe: {
        exec: { command: ['python', 'manage.py', 'health'] },
        initialDelaySeconds: 60,
        periodSeconds: 60,
        timeoutSeconds: 20,
        failureThreshold: 3,
      },
      resources: { requests: { cpu: '100m', memory: '256Mi' } },
    }),

    // The queue only holds job ids; `maintain` refills it from PostgreSQL.
    deployment('redis', {
      containers: [{
        name: 'redis',
        image: 'redis:7-alpine',
        args: ['--save', '', '--appendonly', 'no'],
        ports: [{ containerPort: 6379 }],
        readinessProbe: tcpProbe(6379),
        livenessProbe: tcpProbe(6379),
      }],
    }, backing),
    service('redis', 6379, backing),

    claim('postgres', databaseSize, backing),
    deployment('postgres', {
      containers: [{
        name: 'postgres',
        image: 'postgres:17-alpine',
        env: [
          { name: 'POSTGRES_USER', value: 'transfer' },
          { name: 'POSTGRES_DB', value: 'transfer' },
          {
            name: 'POSTGRES_PASSWORD',
            valueFrom: { secretKeyRef: { name: name('secrets'), key: 'POSTGRES_PASSWORD' } },
          },
          // A fresh volume has lost+found at its root, which initdb refuses.
          { name: 'PGDATA', value: '/var/lib/postgresql/data/pgdata' },
        ],
        ports: [{ containerPort: 5432 }],
        volumeMounts: [{ name: 'data', mountPath: '/var/lib/postgresql/data' }],
        readinessProbe: {
          exec: { command: ['pg_isready', '-U', 'transfer', '-d', 'transfer'] },
          periodSeconds: 10,
        },
        livenessProbe: tcpProbe(5432),
      }],
      volumes: [{ name: 'data', persistentVolumeClaim: { claimName: name('postgres') } }],
    }, backing),
    service('postgres', 5432, backing),

    // Argo CD runs this on every sync, so on every release, after the
    // database is up and before the new app pods start.
    {
      apiVersion: 'batch/v1',
      kind: 'Job',
      metadata: {
        name: name('migrate'),
        annotations: wave(migrations) {
          'argocd.argoproj.io/hook': 'Sync',
          'argocd.argoproj.io/hook-delete-policy': 'BeforeHookCreation',
        },
      },
      spec: {
        backoffLimit: 3,
        template: {
          spec: {
            restartPolicy: 'Never',
            securityContext: { runAsNonRoot: true, runAsUser: 1000 },
            containers: [appContainer {
              name: 'migrate',
              command: ['python', 'manage.py', 'migrate', '--noinput'],
            }],
          },
        },
      },
    },

    {
      apiVersion: 'gateway.networking.k8s.io/v1',
      kind: 'HTTPRoute',
      metadata: { name: app, annotations: wave(apps) },
      spec: {
        parentRefs: [{ name: gateway, namespace: 'gateway', sectionName: gatewaySection }],
        hostnames: [hostname],
        rules: [{
          matches: [{ path: { type: 'PathPrefix', value: '/' + subPath } }],
          // The app gets /jobs/1, not /transfer/jobs/1; DJANGO_SCRIPT_NAME
          // puts the prefix back into the links it writes.
          filters: [{
            type: 'URLRewrite',
            urlRewrite: { path: { type: 'ReplacePrefixMatch', replacePrefixMatch: '/' } },
          }],
          backendRefs: [{ name: name('web'), port: 8000 }],
          // More than the new-transfer checks: TRANSFER_PREFLIGHT_SECONDS
          // (40 s) plus a 10 s logout, all inside one request.
          timeouts: { request: '90s' },
        }],
      },
    },
  ]
