// Deployed by main.bicep with `scope: resourceGroup(storageResourceGroupName)`.
// The contributor role is deliberately scoped to this one usage container: the
// same account holds immutable model artifacts the worker must never overwrite.

@description('Name of the existing storage account containing the usage container.')
param storageAccountName string

@description('Usage container to create and grant write access to.')
param containerName string = 'usage'

@description('Resource ID of the user-assigned managed identity granted access.')
param seedId string

@description('Principal ID of the user-assigned managed identity.')
param principalId string

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource usageContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: containerName
  properties: {
    publicAccess: 'None'
  }
}

resource blobWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(usageContainer.id, seedId, 'storage-blob-data-contributor')
  scope: usageContainer
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
  }
}
