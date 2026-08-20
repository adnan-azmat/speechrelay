@description('Existing storage account containing an immutable model version.')
param storageAccountName string

@description('Blob container holding <version>/se_dicon_int8/ and <version>/sortformer.nemo.')
param modelContainerName string = 'models'

@description('Immutable blob prefix, for example dicon-serve/2026-08-05.')
param modelVersion string

@description('Immutable container image reference. Startup requires an @sha256: digest.')
param containerImage string

@description('Existing private Azure Container Registry containing containerImage.')
param containerRegistryName string

@secure()
@description('SSH public key for break-glass diagnostics; SSH is not exposed by the NSG.')
param sshPublicKey string

param location string = resourceGroup().location
param vmSku string = 'Standard_F32s_v2'

@minValue(2)
@description('''Worker width in WHOLE PHYSICAL CORES. Must fit vmSku: an Azure
"32 vCPU" SKU with SMT is 16 physical cores. Drives both --cpuset-cpus and
DICON_THREADS, which have to agree. The floor is 2: a 1-core worker measured
28.36 s lag p99 with dropped connections (docs/AZURE_VALIDATION.md).''')
param workerCores int = 16
param instanceCount int = 2
param adminUsername string = 'diconops'
param ingressSourcePrefix string = '10.42.2.0/24'
param loadBalancerPrivateIp string = '10.42.1.10'

var prefix = 'dicon'
var modelUrl = 'https://${storageAccountName}.blob.${environment().suffixes.storage}/${modelContainerName}/${modelVersion}'
var cloudInitTemplate = loadTextContent('cloud-init.yaml')
var cloudInit = replace(replace(replace(replace(replace(
  cloudInitTemplate,
  '__MODEL_URL__', modelUrl),
  '__CONTAINER_IMAGE__', containerImage),
  '__REGISTRY_SERVER__', registry.properties.loginServer),
  '__TENANT_ID__', tenant().tenantId),
  '__WORKER_CORES__', string(workerCores))

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: containerRegistryName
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

resource vmss 'Microsoft.Compute/virtualMachineScaleSets@2024-03-01' = {
  name: '${prefix}-workers'
  location: location
  zones: ['1', '2']
  sku: { name: vmSku, tier: 'Standard', capacity: instanceCount }
  identity: { type: 'SystemAssigned' }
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
              typeHandlerVersion: '1.0'
              autoUpgradeMinorVersion: true
              settings: { protocol: 'http', port: 8000, requestPath: '/ready', intervalInSeconds: 10, numberOfProbes: 3, gracePeriod: 900 }
            }
          }
        ]
      }
    }
  }
}

resource blobReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, vmss.id, 'storage-blob-data-reader')
  scope: storage
  properties: {
    principalId: vmss.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
  }
}

resource registryPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, vmss.id, 'acr-pull')
  scope: registry
  properties: {
    principalId: vmss.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}

output privateLoadBalancerIp string = lb.properties.frontendIPConfigurations[0].properties.privateIPAddress
output workerScaleSetName string = vmss.name
