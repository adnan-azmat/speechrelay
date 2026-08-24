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

@description('Immutable blob prefix, for example dicon-serve/2026-08-05.')
param modelVersion string

@description('Immutable container image reference. Startup requires an @sha256: digest. Defaults to build 2892, the registry digest (not the local in-store one) in the one registry this project has -- see docs/DEPLOYMENT.md.')
param containerImage string = 'speechrelayacr.azurecr.io/dicon-serve@sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4'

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

// The three parameters below are the Cloudflare Tunnel ingress switch
// (SR-040 / issue #31). None of them is a secret, for the same reason
// keyVaultName/authSecretName are not: no credential VALUE ever enters this
// template -- the tunnel credential's URL does, and each instance fetches the
// value itself with its managed identity (same path as the worker credential).

@description('''Master switch for Cloudflare Tunnel ingress. Default FALSE and
fully inert when false: the deployed resources and customData are today's
twice-proven SR-092 path with two YAML comment lines added and nothing else.
When true it requires a
non-empty tunnelId (enabling without one fails the deployment outright) and
starts an unprivileged cloudflared on every worker, pointed at the private
load balancer -- see deploy/azure/README.md before enabling. UNVERIFIED ON A
REAL HOST: nothing here has been deployed.''')
param enableCloudflareTunnel bool = false

@description('''UUID of the EXISTING Cloudflare tunnel cloudflared will serve,
as created by `cloudflared tunnel create`. REQUIRED when
enableCloudflareTunnel is true; the deployment fails otherwise. The UUID is
not a secret and may appear in the template and in config.yml; the tunnel's
credential JSON IS a secret and travels only through keyVaultName/
tunnelSecretName.''')
param tunnelId string = ''

@description('''Secret in keyVaultName whose value is the cloudflared tunnel
credential JSON (the credentials file Cloudflare issues for the tunnel).
Resolved against the SAME existing vault as authSecretName and covered by the
SAME Key Vault Secrets User role assignment -- no new vault, no new role.''')
param tunnelSecretName string = 'cloudflare-tunnel-credentials'

param location string = resourceGroup().location

@description('''VM SKU for each worker instance. Defaults to Standard_F32s_v2
(a "32 vCPU" SKU that is 16 physical cores with SMT, matching workerCores=16
below) -- this is the production-intended topology, NOT sized to any
particular subscription's quota. WARNING: at the default instanceCount=2 this
requests 64 vCPU. The speechrelay-dev subscription's centralindia regional
quota is 20 total vCPUs (checked 2026-08-22; 4 already in use elsewhere), so a
default deploy will fail admission outright, and would cost far more than a
test deployment should if it somehow succeeded. Override vmSku and
instanceCount to fit your quota before deploying -- see docs/DEPLOYMENT.md
section 8 and docs/AZURE_VALIDATION.md for what fleet shape (if any) has
actually been measured; only single-host capacity is evidenced today.''')
param vmSku string = 'Standard_F32s_v2'

@minValue(2)
@description('''Worker width in WHOLE PHYSICAL CORES. Must fit vmSku: an Azure
"32 vCPU" SKU with SMT is 16 physical cores. Drives both --cpuset-cpus and
DICON_THREADS, which have to agree. The floor is 2: a 1-core worker measured
28.36 s lag p99 with dropped connections (docs/AZURE_VALIDATION.md).''')
param workerCores int = 16

@description('''Number of warm worker instances. Defaults to 2 (a zonal warm
pair). Combined with vmSku this determines total vCPU requested -- see the
quota warning on vmSku above. The pair (vmSku=Standard_F32s_v2,
instanceCount=2) is NOT sized to fit a 20 vCPU regional quota; override one or
both before deploying into a quota-constrained subscription.''')
param instanceCount int = 2
param adminUsername string = 'diconops'
param ingressSourcePrefix string = '10.42.2.0/24'
param loadBalancerPrivateIp string = '10.42.1.10'

var prefix = 'dicon'
var modelUrl = 'https://${storageAccountName}.blob.${environment().suffixes.storage}/${modelContainerName}/${modelVersion}'
var cloudInitTemplate = loadTextContent('cloud-init.yaml')
// A URL, not a value. customData is retained in deployment history and is
// readable by anyone holding Microsoft.Resources/deployments/read, so the only
// thing that may travel this way is the ADDRESS of the credential; the value
// itself is fetched at boot by the instance's managed identity and never
// leaves the host.
var authSecretUrl = 'https://${keyVaultName}${environment().suffixes.keyvaultDns}/secrets/${authSecretName}?api-version=7.4'
// Same shape, same vault, same api-version as authSecretUrl, and covered by
// the same Key Vault Secrets User assignment -- a URL, never a value.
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
// tunnelId indexes [true][1], which fails the deployment before anything is
// created. check_deploy_assets.py asserts this guard exists in the compiled
// ARM.
var tunnelGuard = [true][enableCloudflareTunnel && empty(tunnelId) ? 1 : 0]

// cloud-init-tunnel.yaml carries BOTH splice halves separated by one marker
// line ('# === runcmd ==='): everything before it joins write_files, everything
// after it joins runcmd. The slots in cloud-init.yaml are YAML COMMENT lines
// ('#__TUNNEL_*_SLOT__'), so the substitution is byte-clean in both states:
// off  -> token replaced with nothing, the line stays a comment, and the file
//         the host receives is pre-SR-040 plus two comment lines;
// on   -> the files half needs an explicit leading newline (it lands directly
//         after the '#'); the runcmd half already starts with one, because the
//         marker line that split the fragment consumed its own newline.
// check_deploy_assets.py proves the off-switch inertness offline.
var tunnelFragmentPinned = replace(replace(loadTextContent('cloud-init-tunnel.yaml'),
  '__CLOUDFLARED_VERSION__', cloudflaredVersion),
  '__CLOUDFLARED_SHA256__', cloudflaredSha256)
var tunnelFragments = split(tunnelFragmentPinned, '# === runcmd ===')
var tunnelOff = ''
var tunnelFilesBlock = enableCloudflareTunnel && tunnelGuard ? format('\n{0}', tunnelFragments[0]) : tunnelOff
var tunnelBootstrapBlock = enableCloudflareTunnel && tunnelGuard ? tunnelFragments[1] : tunnelOff

var cloudInitWithIngressSlots = replace(replace(cloudInitTemplate,
  '__TUNNEL_FILES_SLOT__', tunnelFilesBlock),
  '__TUNNEL_BOOTSTRAP_SLOT__', tunnelBootstrapBlock)
var cloudInit = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(
  cloudInitWithIngressSlots,
  '__MODEL_URL__', modelUrl),
  '__CONTAINER_IMAGE__', containerImage),
  '__REGISTRY_SERVER__', registry.properties.loginServer),
  '__TENANT_ID__', tenant().tenantId),
  '__WORKER_CORES__', string(workerCores)),
  '__AUTH_SECRET_URL__', authSecretUrl),
  '__IDENTITY_CLIENT_ID__', workerIdentity.properties.clientId),
  '__TUNNEL_ID__', tunnelId),
  '__TUNNEL_SECRET_URL__', tunnelSecretUrl),
  '__LOAD_BALANCER_IP__', loadBalancerPrivateIp)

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
    ]
  }
}

resource nsg 'Microsoft.Network/networkSecurityGroups@2024-01-01' = {
  name: '${prefix}-workers-nsg'
  location: location
  properties: {
    securityRules: [
      {
        name: 'service-from-vnet'
        properties: {
          priority: 100
          access: 'Allow'
          direction: 'Inbound'
          protocol: 'Tcp'
          sourceAddressPrefix: ingressSourcePrefix
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '8000'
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
    probes: [
      {
        name: 'ready'
        properties: { protocol: 'Http', port: 8000, requestPath: '/ready', intervalInSeconds: 10, probeThreshold: 3 }
      }
    ]
    loadBalancingRules: [
      {
        name: 'websocket'
        properties: {
          protocol: 'Tcp'
          frontendPort: 8000
          backendPort: 8000
          idleTimeoutInMinutes: 30
          enableTcpReset: true
          frontendIPConfiguration: { id: resourceId('Microsoft.Network/loadBalancers/frontendIPConfigurations', '${prefix}-private-lb', 'private') }
          backendAddressPool: { id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', '${prefix}-private-lb', 'workers') }
          probe: { id: resourceId('Microsoft.Network/loadBalancers/probes', '${prefix}-private-lb', 'ready') }
        }
      }
    ]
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

resource vmss 'Microsoft.Compute/virtualMachineScaleSets@2024-03-01' = {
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
  // Roles-first: the VMSS must not deploy until all three role assignments
  // exist, or the deadlock this resource exists to break is unfixed while
  // looking fixed (SR-093). workerIdentity alone only makes roles-first
  // POSSIBLE by giving ARM a principalId that doesn't depend on the VMSS;
  // this explicit dependsOn is what makes ARM actually schedule it that way.
  dependsOn: [
    blobReaderAssignment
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
        maxUnhealthyInstancePercent: 50
        maxUnhealthyUpgradedInstancePercent: 0
        pauseTimeBetweenBatches: 'PT1M'
        maxSurge: true
      }
    }
    automaticRepairsPolicy: { enabled: true, gracePeriod: 'PT15M' }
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

// The three role assignments below each need their target resource's OWN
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
  }
}
// The assignment above also authorizes the Cloudflare Tunnel credential fetch
// whenever enableCloudflareTunnel=true (SR-040): same vault, same Key Vault
// Secrets User role, only the secret NAME differs (tunnelSecretName vs
// authSecretName). That is deliberate -- no second vault, no second role --
// which is why nothing tunnel-specific appears in the dependsOn list either.

output privateLoadBalancerIp string = lb.properties.frontendIPConfigurations[0].properties.privateIPAddress
output workerScaleSetName string = vmss.name
