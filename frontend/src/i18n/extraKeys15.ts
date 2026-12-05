/**
 * 生成测试用例前的「设备范围」确认（issue #36 后续）。
 *
 * Keyed by the Chinese source text like the other EXTRA batches, so the same
 * literal can be looked up from `t()` without a second indirection table.
 */
export const DEVICE_SCOPE_KEYS: Record<string, [string, string]> = {
  选择本次使用的设备: ['ai.deviceScopeTitle', 'Devices for this run'],
  '需求中没有识别到具体设备。请勾选本次允许使用的设备；未勾选的设备不会提供给 AI。':
    ['ai.deviceScopeHint', 'No specific device was recognised in the requirement. Select the devices this run may use — unselected devices are not sent to the AI.'],
  '至少选择一台设备，或取消后返回补充设备名称。':
    ['ai.deviceScopeRequired', 'Select at least one device, or cancel and name the device in the requirement.'],
  全选: ['ai.deviceScopeAll', 'Select all'],
  本次使用设备: ['ai.scopeUsed', 'Devices used'],
  未使用: ['ai.scopeExcluded', 'Excluded'],
  '需求未提及具体设备，本次未限定设备范围。':
    ['ai.scopeUnscoped', 'The requirement names no device, so no device scope was applied.'],
}
