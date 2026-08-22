// Deployed by main.bicep with `scope: resourceGroup(registryResourceGroupName)`
// so this role assignment lands in the registry's own resource group, which
// may differ from the deployment's resource group.

@description('Name of the existing container registry, resolved in the resource group this module deploys to, to grant AcrPull on.')
param containerRegistryName string

@description('Resource ID of the user-assigned managed identity granted access. Used only to seed a deterministic role assignment name so redeploys are idempotent.')
param seedId string

@description('Principal ID of the user-assigned managed identity.')
param principalId string

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: containerRegistryName
}

resource registryPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, seedId, 'acr-pull')
  scope: registry
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}
