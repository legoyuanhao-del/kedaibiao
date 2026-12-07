import { createHash } from 'node:crypto'

// These fingerprints preserve the former exact source comparisons against
// 365ae69 and 9990b8f, including the approved collection and subtitle edits.
export const approvedFunctions = {
  "showUploadConsentModal": "6ebc8a527160b394a78795bc48ace33879252b4804b559931df10b7a7b309d3d",
  "withUploadConsent": "b7eecbe03dad9e1aa2d76c64002099d44ef15e4e19dba14f1e438de8a916968a",
  "assertUploadWriteConsent": "9b4e6265cb30ac9f9f486df82957f74a7880915c4450228e25ea506e9316e83d",
  "requestServerUrl": "d15627f6537ab98e18b126b96159298739a521f8dfeacf9524c2b026aa3cd3f4",
  "downloadSelectedParts": "734212f692dd3a45393f1485727b2020439187d313bc3cd14997d50220f6ea7f",
  "runBatchImport": "218190b3bcc2108f8e5e3c0b4386e1b30be9d5dc72ef77b7c614e33083ac19a7",
  "openLibraryForCreator": "21ca2870ff8c2e32558eec480f8485c06fd273d6bdc1e7babe6e0e201e6941f0",
  "getVideoData": "efa4623967e526c00eb269ba0d9b5d4e103142765e14f6bf03c2980c6f012ca7",
  "saveAllToServer": "86bebe5488d61a5be54ab4b0295b98446ed8f9c6be48df76e23cf0c73d4cd7b6"
}
export const approvedSpacePanel = 'e178707a07cb1d1827cb65205be333316e083ea96ee23cf6baa7c95ca6c27931'

export function fingerprint(source) {
  return createHash('sha256').update(source).digest('hex')
}
