// Deployed by main.bicep with `scope: resourceGroup(storageResourceGroupName)`.
// This account-wide policy is deliberately limited to content prefixes because
// the same account also holds model artifacts and usage journals. Lifecycle is
// the server-side retention backstop; the control plane enforces each session's
// exact window and the worker reaper remains a second pass.

@description('Name of the existing storage account containing the content container.')
param storageAccountName string

@description('Private container holding opted-in session audio and transcripts.')
param contentContainerName string = 'content'

@description('Blob-name prefix below the content container for versioned session content.')
param contentBlobPrefix string = 'content/v1'

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

// prefixMatch includes the container name. The blob name also starts with
// content/v1, so content/content/v1 below is intentional.
var contentPrefix = '${contentContainerName}/${contentBlobPrefix}'

resource lifecyclePolicy 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'content-expire-7d'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: [
                'blockBlob'
              ]
              prefixMatch: [
                '${contentPrefix}/7d'
              ]
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterCreationGreaterThan: 7
                }
              }
            }
          }
        }
        {
          name: 'content-expire-30d'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: [
                'blockBlob'
              ]
              prefixMatch: [
                '${contentPrefix}/30d'
              ]
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterCreationGreaterThan: 30
                }
              }
            }
          }
        }
        {
          name: 'content-expire-90d'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: [
                'blockBlob'
              ]
              prefixMatch: [
                '${contentPrefix}/90d'
              ]
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterCreationGreaterThan: 90
                }
              }
            }
          }
        }
      ]
    }
  }
}
