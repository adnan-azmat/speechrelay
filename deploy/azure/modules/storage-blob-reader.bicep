// Deployed by main.bicep with `scope: resourceGroup(storageResourceGroupName)`
// so this role assignment lands in the storage account's own resource group,
// which may differ from the deployment's resource group (main.bicep no longer
// assumes storage, registry and vault share one resource group).

@description('Name of the existing storage account, resolved in the resource group this module deploys to, to grant Storage Blob Data Reader on.')
param storageAccountName string

@description('Resource ID of the user-assigned managed identity granted access. Used only to seed a deterministic role assignment name so redeploys are idempotent.')
param seedId string

@description('Principal ID of the user-assigned managed identity.')
param principalId string

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource blobReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, seedId, 'storage-blob-data-reader')
  scope: storage
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
  }
}
