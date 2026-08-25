// Deployed by main.bicep with `scope: resourceGroup(keyVaultResourceGroupName)`
// so this role assignment lands in the vault's own resource group, which may
// differ from the deployment's resource group.

@description('Name of the existing Key Vault, resolved in the resource group this module deploys to, to grant Key Vault Secrets User on.')
param keyVaultName string

@description('Resource ID of the user-assigned managed identity granted access. Used only to seed a deterministic role assignment name so redeploys are idempotent.')
param seedId string

@description('Principal ID of the user-assigned managed identity.')
param principalId string

@description('Optional individual secret name. When set, grant only that secret; otherwise retain vault-wide access.')
param secretName string = ''

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource secret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = if (!empty(secretName)) {
  name: secretName
  parent: vault
}

resource vaultSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (empty(secretName)) {
  name: guid(vault.id, seedId, 'key-vault-secrets-user')
  scope: vault
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    // Key Vault Secrets User: get/list secret VALUES and nothing else. The
    // vault must be in RBAC mode for this to have any effect; an access-policy
    // vault ignores it silently and every instance fails the fetch, retries for
    // ten minutes, and is then reimaged with its journal.
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

resource secretSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(secretName)) {
  name: guid(secret.id, seedId, 'key-vault-secrets-user')
  scope: secret
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}
