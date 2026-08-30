// Deployed by main.bicep with `scope: resourceGroup(storageResourceGroupName)`.
// The contributor role is deliberately scoped to this one key-store table: the
// same account may hold other tables the worker must never read or overwrite.

@description('Name of the existing storage account containing the key-store table.')
param storageAccountName string

@description('Key-store table to create and grant access to.')
param tableName string = 'apikeys'

@description('Resource ID of the user-assigned managed identity granted access.')
param seedId string

@description('Principal ID of the user-assigned managed identity.')
param principalId string

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

resource keystoreTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tableService
  name: tableName
}

resource tableContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keystoreTable.id, seedId, 'storage-table-data-contributor')
  scope: keystoreTable
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3')
  }
}
