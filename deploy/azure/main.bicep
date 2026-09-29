@description('Existing storage account containing an immutable model version.')
param storageAccountName string

@description('''Resource group containing storageAccountName. Defaults to
this deployment's own resource group, so a co-located deployment where
storage, registry and vault all live alongside the deployment is unchanged.
Set explicitly when the storage account lives in a different resource group
than this deployment targets -- the real speechrelayartifacts/speechrelayacr/
kv-speechrelay-dev estate is split across two resource groups, so leaving all
three of these at the default fails against it.''')
param storageResourceGroupName string = resourceGroup().name

@description('Blob container holding <version>/se_dicon_int8/ and <version>/sortformer.nemo.')
param modelContainerName string = 'models'

@description('Private container receiving rotated usage journals.')
param usageContainerName string = 'usage'

@description('Private container receiving opted-in session audio and transcripts.')
param contentContainerName string = 'content'

@description('''Azure Table holding hashed API key records. The control plane
WRITES this table and the worker READS it; a playground token is only
authenticable because both sides address the same table. TableKeyStore imports
the Azure SDK at construction and raises if it is missing, so a worker
configured for this backend on an image without those packages does not start
at all -- check_deploy_assets.py couples the two.''')
param keystoreTableName string = 'apikeys'

@description('Immutable blob prefix, for example dicon-serve/2026-08-05.')
param modelVersion string

@description('''Immutable container image reference. Startup requires an @sha256:
digest. Defaults to ACR Tasks tag cus, pushed 2026-09-29 from dicon_serve
69c0ed4 by scripts/acr_build.sh --push on the host (Actions was refusing jobs
for billing): cur's pipeline, and stored sessions keep the conversation's
turns (#268). Its build gates passed: architecture amd64, 196/196 constraint
pins, and an in-image tier of 815 passed, 26 skipped, 35 deselected. The
fleet ran cur (66c0212e...) before it -- see docs/AZURE_VALIDATION.md
section 41.''')
param containerImage string = 'speechrelayacr.azurecr.io/dicon-serve@sha256:33d1eb6082752d5628f5abf22dd0a446515474468390b8440026ca69022d8793'

@description('Existing private Azure Container Registry containing containerImage. Defaults to speechrelayacr, the only registry this project has (Basic, centralindia, admin user and anonymous pull both disabled).')
param containerRegistryName string = 'speechrelayacr'

@description('''Resource group containing containerRegistryName. Defaults to
this deployment's own resource group. Set explicitly when the registry lives
in a different resource group than this deployment targets.''')
param registryResourceGroupName string = resourceGroup().name

@secure()
@description('SSH public key for break-glass diagnostics; SSH is not exposed by the NSG.')
param sshPublicKey string

// keyVaultName and authSecretName are deliberately NOT @secure(). Neither is a
// secret: no credential VALUE ever enters this template. customData carries the
// vault's secret URL and each instance fetches the value itself with its
// managed identity, so the only thing @secure() would achieve is blanking the
// vault and secret name out of the deployment history -- the exact two facts an
// operator needs to diagnose a failing fetch on an instance that is about to be
// reimaged.
@description('''EXISTING Key Vault holding the worker auth credential. This
template never creates it: soft-delete reserves a deleted vault name for 90
days, so a template that OWNS the vault cannot redeploy after any deletion.
Create it once, by hand, in RBAC mode.''')
param keyVaultName string

@description('''Resource group containing keyVaultName. Defaults to this
deployment's own resource group. Set explicitly when the vault lives in a
different resource group than this deployment targets.''')
param keyVaultResourceGroupName string = resourceGroup().name

@description('''Secret in keyVaultName whose value is the body of
/etc/dicon/credential: one accepted credential per line. Several lines are
accepted at once so a rotation costs no 401s.''')
param authSecretName string = 'worker-auth-header'

// The parameters below are the Cloudflare Tunnel ingress switch
// (SR-040 / issue #31). None of them is a secret, for the same reason
// keyVaultName/authSecretName are not: no credential VALUE ever enters this
// template -- the tunnel credential's URL does, and each instance fetches the
// value itself with its managed identity (same path as the worker credential).

@description('''Master switch for Cloudflare Tunnel ingress. Default FALSE and
fully inert when false for compute: the ingress subnet and its NSG are still
created because they cost nothing and the worker NSG must reference a prefix
that really exists, but no ingress VMSS, ingress identity, or ingress role
assignment is created. When true it requires non-empty tunnelId and
tunnelHostname and starts cloudflared in its own ingress tier.''')
param enableCloudflareTunnel bool = false

@description('''UUID of the EXISTING Cloudflare tunnel cloudflared will serve,
as created by `cloudflared tunnel create`. REQUIRED when
enableCloudflareTunnel is true; the deployment fails otherwise. The UUID is
not a secret and may appear in the template and in config.yml; the tunnel's
credential JSON IS a secret and travels only through keyVaultName/
tunnelSecretName.''')
param tunnelId string = ''

@description('''Secret in keyVaultName whose value is the cloudflared tunnel
credential JSON (the credentials file Cloudflare issues for the tunnel).''')
param tunnelSecretName string = 'cloudflare-tunnel-credentials'

@description('Public hostname served by the Cloudflare tunnel. Required when enableCloudflareTunnel is true.')
param tunnelHostname string = ''

param location string = resourceGroup().location

@description('''VM SKU for each worker instance. Standard_F16als_v6 is 16 vCPU
which on the AMD Falsv6 family is 16 physical cores, SMT off (measured,
AZURE_VALIDATION.md). This is the host type every 2x8 and 4x4 capacity number
in this repo was measured on (sr-mt-01, EPYC 9V74). At the default
instanceCount=1 it requests 16 vCPU, which fits this subscription's 20-vCPU
centralindia regional quota. WARNING: workersPerVm * workerCores must not
exceed the SKU's PHYSICAL core count. Override vmSku and instanceCount to fit
your quota before deploying -- see docs/DEPLOYMENT.md section 8 and
docs/AZURE_VALIDATION.md for what fleet shape (if any) has actually been
measured; only single-host capacity is evidenced today.''')
param vmSku string = 'Standard_F16als_v6'

@allowed([
  'heat4'
  'dicon'
])
@description('''ASR engine the workers run. heat4 is the served default (owner,
2026-09-27): N3 fp32 with the pre-quantized HEAT4 int8 ASR from the bundle's
heat4_int8/, up to eight speakers, MT only, one session per worker: two
8-core workers per VM, two sessions (the default since #259: flat on the fleet,
AZURE_VALIDATION section 37), or one 16-core worker (workersPerVm=1,
workerCores=16). The heat4LayoutGuard below refuses anything else, and so
does the worker at start. dicon is the rollback: pass it with workersPerVm=2, workerCores=8 and
maxSpeakersPerSession=2, the layout measured for it.''')
param asrEngine string = 'heat4'

@minValue(2)
@description('''Worker width in WHOLE PHYSICAL CORES. Must fit vmSku: an Azure
SKU's vCPU count is not always its physical-core count. This is the width of
ONE worker; the default gives each of two HEAT4 workers half of a 16-core VM
(#259: one session on 8 cores keeps pace with 16 since #258). Drives both --cpuset-cpus and
DICON_THREADS, which have to agree. The floor is 2: a 1-core worker measured
28.36 s lag p99 with dropped connections (docs/AZURE_VALIDATION.md).''')
param workerCores int = 8

@minValue(1)
@maxValue(8)
@description('''Workers started on each VM. HEAT4 serves one session per worker:
two 8-core workers (the default) or one 16-core worker. The dicon rollback layout is two 8-core
workers with a 2-speaker cap (owner, 2026-08-30; AZURE_VALIDATION.md §23).
workersPerVm * workerCores must not exceed the SKU's PHYSICAL core count.''')
param workersPerVm int = 2

@minValue(1)
@maxValue(8)
@description('''Maximum speakers a session on this fleet may declare, passed to
the worker as DICON_MAX_SPEAKERS_PER_SESSION. HEAT4 serves up to eight (N3 has
eight identities, four recognized at once). For the dicon rollback this is half
of the admission key: config.py keys measured capacity by (worker cores,
speaker cap), an 8-core worker carries THREE 2-speaker sessions but only ONE
4-speaker session (AZURE_VALIDATION.md §25 and §18), and 4 is its ceiling.
check_deploy_assets.py asserts the default layout.''')
param maxSpeakersPerSession int = 8

@description('''Number of warm worker instances. Defaults to one instance, the
go-live posture the owner chose: a single on-demand VM the owner starts and
deallocates by hand, under a ~$500/month ceiling. One instance is not
redundant: there is no zonal pair, and an instance replacement is an outage.
Combined with vmSku this determines total vCPU requested -- see the quota
warning on vmSku above. rollingUnhealthyPercent already opens the rolling gate
to 100% below three instances.''')
param instanceCount int = 1

// On 2026-08-31 ApplicationHealthLinux HTTP probes caused 15-minute
// delete-and-recreate loops because neither endpoint returned
// ApplicationHealthState. Ingress now has a passing TCP probe, so its repairs
// default on; worker repairs stay off until a published image whose /ready
// returns ApplicationHealthState is verified on a booted instance.
@description('''Controls automatic repairs for workers. Defaults false because
the current worker /ready response cannot pass ApplicationHealthLinux HTTP
health checks. Set true only after a published image whose /ready returns
ApplicationHealthState has been verified on a booted instance.''')
param enableWorkerAutomaticRepairs bool = false

@description('''Controls automatic repairs for ingress. Defaults true because
the cloudflared TCP health probe can pass by connecting to its metrics
listener.''')
param enableIngressAutomaticRepairs bool = true

param adminUsername string = 'diconops'
param ingressSubnetPrefix string = '10.42.2.0/24'
param ingressSourcePrefix string = ingressSubnetPrefix
param loadBalancerPrivateIp string = '10.42.1.10'

@description('VM SKU for the ingress-only cloudflared tier; it pulls no model or container.')
param ingressVmSku string = 'Standard_B2ts_v2'

@description('''Ingress replicas are failover/HA only, not throughput: measured
tunnel replicas do not load balance, so a second replica buys availability rather
than capacity. Defaults to one ingress instance by owner decision (2026-08-31):
centralindia has a binding 20-vCPU Total Regional vCPU cap that counts every VM
family; one Standard_F16als_v6 worker (16 vCPU) plus one Standard_B2ts_v2 ingress
VM (2 vCPU) requests 18/20 vCPU, leaving two vCPU of headroom for a rolling
update. Two ingress instances request 20/20 with no headroom.''')
param ingressInstanceCount int = 1

var prefix = 'dicon'
var modelUrl = 'https://${storageAccountName}.blob.${environment().suffixes.storage}/${modelContainerName}/${modelVersion}'
var keystoreTableEndpoint = 'https://${storageAccountName}.table.${environment().suffixes.storage}'
var cloudInitTemplate = loadTextContent('cloud-init.yaml')
var ingressCloudInitTemplate = loadTextContent('cloud-init-ingress.yaml')
// A URL, not a value. customData is retained in deployment history and is
// readable by anyone holding Microsoft.Resources/deployments/read, so the only
// thing that may travel this way is the ADDRESS of the credential; the value
// itself is fetched at boot by the instance's managed identity and never
// leaves the host.
var authSecretUrl = 'https://${keyVaultName}${environment().suffixes.keyvaultDns}/secrets/${authSecretName}?api-version=7.4'
var tunnelSecretUrl = 'https://${keyVaultName}${environment().suffixes.keyvaultDns}/secrets/${tunnelSecretName}?api-version=7.4'
// Hash-pinned cloudflared (SR-040). Pinned by downloading the tagged release
// artifact and hashing it on 2026-08-24 (version confirmed with `--version`);
// never trust a remembered hash when bumping this. amd64 only: the int8
// artifact is FBGEMM-packed x86 (invariant 7).
var cloudflaredVersion = '2026.8.2'
var cloudflaredSha256 = 'fcfb02b575a52ca1af2e3267af4e1517bcdeb30ac48c834c69abaed3c0576ad2'

// Deployment-time assert: ARM has no assert(), so a misconfigured pair of
// parameters raises the established array-index-out-of-bounds error instead
// of booting a tunnel that cannot authenticate. The expression evaluates to
// true in every legitimate case; enableCloudflareTunnel=true with an empty
// tunnelId or tunnelHostname indexes [true][1], which fails the deployment before anything is
// created. check_deploy_assets.py asserts this guard exists in the compiled
// ARM.
var tunnelGuard = [true][enableCloudflareTunnel && (empty(tunnelId) || empty(tunnelHostname)) ? 1 : 0]
// Fails the deployment (index out of range) before any VM boots a HEAT4 layout
// other than one worker, or two workers of at most 8 cores; the worker would
// refuse it at start.
var heat4LayoutGuard = [true][asrEngine == 'heat4' && (workersPerVm > 2 || (workersPerVm == 2 && workerCores > 8)) ? 1 : 0]
// A cap, not a reservation. The HEAT4 demo ran in a 24 GiB container; the
// pre-quantized artifact peaked at 2.86 GiB RSS on Slurm (15895-15897). The
// dicon workers keep the 6 GiB measured for two of them per VM; two HEAT4
// workers split the VM's 32 GiB.
var workerMemory = asrEngine == 'heat4' ? (workersPerVm == 1 ? '24g' : '12g') : '6g'
var ingressCloudInitPinned = replace(replace(ingressCloudInitTemplate,
  '__CLOUDFLARED_VERSION__', cloudflaredVersion),
  '__CLOUDFLARED_SHA256__', cloudflaredSha256)
var cloudInit = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(
  cloudInitTemplate,
  '__ASR_ENGINE__', asrEngine),
  '__WORKER_MEMORY__', workerMemory),
  '__MODEL_URL__', modelUrl),
  '__CONTAINER_IMAGE__', containerImage),
  '__REGISTRY_SERVER__', registry.properties.loginServer),
  '__TENANT_ID__', tenant().tenantId),
  '__WORKER_CORES__', string(workerCores)),
  '__WORKERS_PER_VM__', string(workersPerVm)),
  '__MAX_SPEAKERS_PER_SESSION__', string(maxSpeakersPerSession)),
  '__AUTH_SECRET_URL__', authSecretUrl),
  '__IDENTITY_CLIENT_ID__', workerIdentity.properties.clientId),
  '__USAGE_BLOB_ACCOUNT__', storageAccountName),
  '__USAGE_BLOB_CONTAINER__', usageContainerName),
  '__CONTENT_BLOB_ACCOUNT__', storageAccountName),
  '__CONTENT_BLOB_CONTAINER__', contentContainerName),
  '__KEYSTORE_TABLE_ENDPOINT__', keystoreTableEndpoint),
  '__KEYSTORE_TABLE_NAME__', keystoreTableName),
  '__INGRESS_SUBNET_PREFIX__', ingressSubnetPrefix)
var ingressCloudInit = replace(replace(replace(replace(replace(replace(
  ingressCloudInitPinned,
  '__TUNNEL_ID__', tunnelId),
  '__TUNNEL_HOSTNAME__', tunnelHostname),
  '__TUNNEL_SECRET_URL__', tunnelSecretUrl),
  '__IDENTITY_CLIENT_ID__', ingressIdentity!.properties.clientId),
  '__LOAD_BALANCER_IP__', loadBalancerPrivateIp),
  '__WORKERS_PER_VM__', string(workersPerVm))
// At capacity 1-2 there is no such thing as a safe rolling upgrade -- a single
// unhealthy instance is already 50-100% of the fleet, so a 50% gate makes the
// scale set permanently un-updatable (measured on RG sr-tunnel-proof,
// 2026-08-24: MaxUnhealthyInstancePercentExceededBeforeRollingUpgrade, recovery
// required deleting the VMSS by hand). Below three instances the gate is
// therefore opened rather than pretending it protects anything.
var rollingUnhealthyPercent = instanceCount < 3 ? 100 : 50
var ingressRollingUnhealthyPercent = ingressInstanceCount < 3 ? 100 : 50

// storageAccountName and keyVaultName are read only as strings above (the URL
// substitutions do not need any property off the resources), so there is no
// top-level `existing` declaration for them here -- only registry needs one,
// for registry.properties.loginServer just below. Each still gets its own
// role assignment, granted from a module scoped to its own resource group
// (modules/*.bicep): an existing resource declared with a cross-resource-group
// `scope:` can be read from here, but BCP139 forbids an inline
// Microsoft.Authorization/roleAssignments resource from targeting it directly,
// since role assignments must be deployed at the scope they apply to.

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: containerRegistryName
  scope: resourceGroup(registryResourceGroupName)
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: '${prefix}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.42.0.0/16'] }
    subnets: [
      {
        name: 'workers'
        properties: {
          addressPrefix: '10.42.1.0/24'
          networkSecurityGroup: { id: nsg.id }
          natGateway: { id: nat.id }
        }
      }
      {
        name: 'ingress'
        properties: {
          addressPrefix: ingressSubnetPrefix
          networkSecurityGroup: { id: ingressNsg.id }
          natGateway: { id: nat.id }
        }
      }
    ]
  }
}

resource nsg 'Microsoft.Network/networkSecurityGroups@2024-01-01' = {
  name: '${prefix}-workers-nsg'
  location: location
  properties: {
    securityRules: [for workerIndex in range(0, workersPerVm): {
        name: 'service-from-vnet-${8000 + workerIndex}'
        properties: {
          priority: 100 + workerIndex
          access: 'Allow'
          direction: 'Inbound'
          protocol: 'Tcp'
          sourceAddressPrefix: ingressSourcePrefix
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '${8000 + workerIndex}'
        }
      }
    ]
  }
}

resource ingressNsg 'Microsoft.Network/networkSecurityGroups@2024-01-01' = {
  name: '${prefix}-ingress-nsg'
  location: location
  properties: {
    securityRules: [
      // Overrides Azure's default AllowVnetInBound. Debug both private tiers
      // through az vmss run-command invoke: neither has a public IP or SSH rule.
      {
        name: 'deny-inbound-all'
        properties: {
          priority: 4096
          access: 'Deny'
          direction: 'Inbound'
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
    ]
  }
}

resource outboundIp 'Microsoft.Network/publicIPAddresses@2024-01-01' = {
  name: '${prefix}-nat-ip'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource nat 'Microsoft.Network/natGateways@2024-01-01' = {
  name: '${prefix}-nat'
  location: location
  sku: { name: 'Standard' }
  properties: {
    idleTimeoutInMinutes: 10
    publicIpAddresses: [{ id: outboundIp.id }]
  }
}

resource lb 'Microsoft.Network/loadBalancers@2024-01-01' = {
  name: '${prefix}-private-lb'
  location: location
  sku: { name: 'Standard' }
  properties: {
    frontendIPConfigurations: [
      {
        name: 'private'
        properties: {
          privateIPAllocationMethod: 'Static'
          privateIPAddress: loadBalancerPrivateIp
          subnet: { id: vnet.properties.subnets[0].id }
        }
      }
    ]
    backendAddressPools: [{ name: 'workers' }]
    probes: [for workerIndex in range(0, workersPerVm): {
      name: 'probe-${8000 + workerIndex}'
      properties: { protocol: 'Http', port: 8000 + workerIndex, requestPath: '/ready', intervalInSeconds: 10, probeThreshold: 3 }
    }]
    loadBalancingRules: [for workerIndex in range(0, workersPerVm): {
        name: 'rule-${8000 + workerIndex}'
        properties: {
          protocol: 'Tcp'
          frontendPort: 8000 + workerIndex
          backendPort: 8000 + workerIndex
          idleTimeoutInMinutes: 30
          enableTcpReset: true
          frontendIPConfiguration: { id: resourceId('Microsoft.Network/loadBalancers/frontendIPConfigurations', '${prefix}-private-lb', 'private') }
          backendAddressPool: { id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', '${prefix}-private-lb', 'workers') }
          probe: { id: resourceId('Microsoft.Network/loadBalancers/probes', '${prefix}-private-lb', 'probe-${8000 + workerIndex}') }
        }
    }]
  }
}

// User-assigned so it exists (and has a principalId) BEFORE the VMSS is
// deployed, which is what lets the three role assignments below deploy
// before the VMSS instead of after it. A system-assigned identity's
// principalId only exists once the VMSS itself has deployed, which is
// exactly the ordering deadlock this resource exists to break: the roles
// unlock the Key Vault read, ACR pull and blob read that /ready depends on,
// so the VMSS's own health probe cannot pass until the roles are already
// live (SR-093).
resource workerIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-worker-identity'
  location: location
}

resource ingressIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (enableCloudflareTunnel) {
  name: '${prefix}-ingress-identity'
  location: location
}

resource vmss 'Microsoft.Compute/virtualMachineScaleSets@2024-03-01' = if (heat4LayoutGuard) {
  name: '${prefix}-workers'
  location: location
  zones: ['1', '2']
  sku: { name: vmSku, tier: 'Standard', capacity: instanceCount }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${workerIdentity.id}': {}
    }
  }
  // Roles-first: the VMSS must not deploy until all six role assignments
  // exist, or the deadlock this resource exists to break is unfixed while
  // looking fixed (SR-093). workerIdentity alone only makes roles-first
  // POSSIBLE by giving ARM a principalId that doesn't depend on the VMSS;
  // this explicit dependsOn is what makes ARM actually schedule it that way.
  dependsOn: [
    blobReaderAssignment
    blobWriterAssignment
    contentBlobWriterAssignment
    tableContributorAssignment
    registryPullAssignment
    secretsUserAssignment
  ]
  properties: {
    orchestrationMode: 'Uniform'
    overprovision: false
    upgradePolicy: {
      mode: 'Rolling'
      rollingUpgradePolicy: {
        maxBatchInstancePercent: 50
        maxUnhealthyInstancePercent: rollingUnhealthyPercent
        maxUnhealthyUpgradedInstancePercent: rollingUnhealthyPercent
        pauseTimeBetweenBatches: 'PT1M'
        maxSurge: true
      }
    }
    automaticRepairsPolicy: { enabled: enableWorkerAutomaticRepairs, gracePeriod: 'PT15M' }
    virtualMachineProfile: {
      osProfile: {
        computerNamePrefix: prefix
        adminUsername: adminUsername
        customData: base64(cloudInit)
        linuxConfiguration: {
          disablePasswordAuthentication: true
          ssh: { publicKeys: [{ path: '/home/${adminUsername}/.ssh/authorized_keys', keyData: sshPublicKey }] }
        }
      }
      storageProfile: {
        imageReference: { publisher: 'Canonical', offer: '0001-com-ubuntu-server-jammy', sku: '22_04-lts-gen2', version: 'latest' }
        osDisk: { createOption: 'FromImage', managedDisk: { storageAccountType: 'Premium_LRS' }, diskSizeGB: 64 }
      }
      networkProfile: {
        networkInterfaceConfigurations: [
          {
            name: 'worker-nic'
            properties: {
              primary: true
              enableAcceleratedNetworking: true
              ipConfigurations: [
                {
                  name: 'worker-ip'
                  properties: {
                    subnet: { id: vnet.properties.subnets[0].id }
                    loadBalancerBackendAddressPools: [{ id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', '${prefix}-private-lb', 'workers') }]
                  }
                }
              ]
            }
          }
        ]
      }
      extensionProfile: {
        extensions: [
          {
            name: 'ready-health'
            // Instance-level auto-repair keys off worker 0; workers 1..3 can be dead while the instance still reports healthy, and the per-worker LB probes are what keep traffic off a dead worker.
            // ApplicationHealthLinux HTTP reports "Response body key 'ApplicationHealthState' has invalid value ''" until the worker image changes /ready; that separately tracked image has not been published (issue #12).
            properties: {
              publisher: 'Microsoft.ManagedServices'
              type: 'ApplicationHealthLinux'
              typeHandlerVersion: '2.0'
              autoUpgradeMinorVersion: true
              settings: { protocol: 'http', port: 8000, requestPath: '/ready', intervalInSeconds: 10, numberOfProbes: 3, gracePeriod: 900 }
            }
          }
        ]
      }
    }
  }
}

resource ingressVmss 'Microsoft.Compute/virtualMachineScaleSets@2024-03-01' = if (enableCloudflareTunnel && tunnelGuard) {
  name: '${prefix}-ingress'
  location: location
  zones: ['1', '2']
  sku: { name: ingressVmSku, tier: 'Standard', capacity: ingressInstanceCount }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${ingressIdentity.id}': {} }
  }
  dependsOn: [ ingressSecretsUserAssignment ]
  properties: {
    orchestrationMode: 'Uniform'
    overprovision: false
    upgradePolicy: {
      mode: 'Rolling'
      rollingUpgradePolicy: {
        maxBatchInstancePercent: 50
        maxUnhealthyInstancePercent: ingressRollingUnhealthyPercent
        maxUnhealthyUpgradedInstancePercent: ingressRollingUnhealthyPercent
        pauseTimeBetweenBatches: 'PT1M'
        maxSurge: true
      }
    }
    automaticRepairsPolicy: { enabled: enableIngressAutomaticRepairs, gracePeriod: 'PT15M' }
    virtualMachineProfile: {
      osProfile: {
        computerNamePrefix: '${prefix}ing'
        adminUsername: adminUsername
        customData: base64(ingressCloudInit)
        linuxConfiguration: {
          disablePasswordAuthentication: true
          ssh: { publicKeys: [{ path: '/home/${adminUsername}/.ssh/authorized_keys', keyData: sshPublicKey }] }
        }
      }
      storageProfile: {
        imageReference: { publisher: 'Canonical', offer: '0001-com-ubuntu-server-jammy', sku: '22_04-lts-gen2', version: 'latest' }
        osDisk: { createOption: 'FromImage', managedDisk: { storageAccountType: 'Premium_LRS' }, diskSizeGB: 64 }
      }
      networkProfile: {
        networkInterfaceConfigurations: [
          {
            name: 'ingress-nic'
            properties: {
              primary: true
              ipConfigurations: [{ name: 'ingress-ip', properties: { subnet: { id: vnet.properties.subnets[1].id } } }]
            }
          }
        ]
      }
      extensionProfile: {
        extensions: [
          {
            name: 'ready-health'
            // cloudflared's response body cannot be changed and does not carry ApplicationHealthState, so HTTP can never pass here. TCP to its metrics listener on 2000 proves the daemon is up and listening; it deliberately does not prove the tunnel is connected to Cloudflare's edge, a known accepted weakness of this probe.
            properties: {
              publisher: 'Microsoft.ManagedServices'
              type: 'ApplicationHealthLinux'
              typeHandlerVersion: '2.0'
              autoUpgradeMinorVersion: true
              settings: { protocol: 'tcp', port: 2000, intervalInSeconds: 10, numberOfProbes: 3, gracePeriod: 300 }
            }
          }
        ]
      }
    }
  }
}

// The four role assignments below each need their target resource's OWN
// resource group as the deployment scope (Microsoft.Authorization/
// roleAssignments must be deployed at the scope it applies to -- BCP139 rules
// out doing this inline against a cross-resource-group `existing` reference),
// so each is a module rather than an inline resource. The GUID seed (target
// resource id + workerIdentity.id + a literal role tag) is seeded off the
// user-assigned identity, NOT the vmss: seeding off vmss.id (or any other
// vmss.* reference) would put an implicit dependsOn on the VMSS on every one
// of these modules and silently reinstate the SR-093 deadlock while every
// visible line looked fixed. principalId is also read off workerIdentity for
// the same reason -- these modules must not reference `vmss` at all, so that
// ARM is free to deploy them before it.
//
// Role assignment NAMES therefore changed from the pre-SR-093 template (the
// GUID seed changed): fine, since no live deployment exists to preserve
// (sr-deploy-proof was deleted 2026-08-22).

module blobReaderAssignment 'modules/storage-blob-reader.bicep' = {
  name: 'dicon-blob-reader-assignment'
  scope: resourceGroup(storageResourceGroupName)
  params: {
    storageAccountName: storageAccountName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
  }
}

module blobWriterAssignment 'modules/storage-blob-writer.bicep' = {
  name: 'dicon-blob-writer-assignment'
  scope: resourceGroup(storageResourceGroupName)
  params: {
    storageAccountName: storageAccountName
    containerName: usageContainerName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
  }
}

// Session content is customer audio and transcripts, so the worker gets the
// same write-only data-plane grant it has for usage journals -- a separate
// container, never a broader scope. Data-plane RBAC is independent of the
// control plane: subscription Owner grants no Blob data access at all.
module contentBlobWriterAssignment 'modules/storage-blob-writer.bicep' = {
  name: 'dicon-content-blob-writer-assignment'
  scope: resourceGroup(storageResourceGroupName)
  params: {
    storageAccountName: storageAccountName
    containerName: contentContainerName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
  }
}

module contentLifecycle 'modules/storage-lifecycle.bicep' = {
  name: 'dicon-content-lifecycle'
  scope: resourceGroup(storageResourceGroupName)
  params: {
    storageAccountName: storageAccountName
    contentContainerName: contentContainerName
  }
}

module tableContributorAssignment 'modules/storage-table-contributor.bicep' = {
  name: 'dicon-table-contributor-assignment'
  scope: resourceGroup(storageResourceGroupName)
  params: {
    storageAccountName: storageAccountName
    tableName: keystoreTableName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
  }
}

module registryPullAssignment 'modules/registry-pull.bicep' = {
  name: 'dicon-registry-pull-assignment'
  scope: resourceGroup(registryResourceGroupName)
  params: {
    containerRegistryName: containerRegistryName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
  }
}

module secretsUserAssignment 'modules/vault-secrets-user.bicep' = {
  name: 'dicon-secrets-user-assignment'
  scope: resourceGroup(keyVaultResourceGroupName)
  params: {
    keyVaultName: keyVaultName
    seedId: workerIdentity.id
    principalId: workerIdentity.properties.principalId
    secretName: authSecretName
  }
}

// The worker identity is scoped only to authSecretName. When enabled, the
// separate ingress identity gets a second, per-secret assignment only for
// tunnelSecretName; it receives neither registry pull nor blob-reader access.
module ingressSecretsUserAssignment 'modules/vault-secrets-user.bicep' = if (enableCloudflareTunnel) {
  name: 'dicon-ingress-secrets-user-assignment'
  scope: resourceGroup(keyVaultResourceGroupName)
  params: {
    keyVaultName: keyVaultName
    seedId: ingressIdentity!.id
    principalId: ingressIdentity!.properties.principalId
    secretName: tunnelSecretName
  }
}

output privateLoadBalancerIp string = lb.properties.frontendIPConfigurations[0].properties.privateIPAddress
output workerScaleSetName string = vmss.name
