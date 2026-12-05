/**
 * AI 助手 CAN DBC 支持（issue #35）的界面文案。
 *
 * Keyed by the Chinese source text like the other EXTRA batches, so the same
 * literal can be looked up from `t()` without a second indirection table.
 */
export const DBC_AI_KEYS: Record<string, [string, string]> = {
  // ---- DBC 查看器（AI 助手页签 + DBC 数据库页面共用） ----
  文件大小: ['dbc.size', 'Size'],
  发送节点: ['dbc.sender', 'Sender'],
  标准帧: ['dbc.frameStd', 'Standard frame'],
  扩展帧: ['dbc.frameExt', 'Extended frame'],
  最小值: ['dbc.min', 'Min'],
  最大值: ['dbc.max', 'Max'],
  量程: ['dbc.range', 'Range'],
  '枚举 / 备注': ['dbc.choicesComment', 'Choices / note'],
  原始值: ['dbc.rawValue', 'Raw value'],
  含义: ['dbc.choiceText', 'Meaning'],
  '物理值 = 原始值 × 系数 + 偏移': ['dbc.formula', 'Physical value = raw value × factor + offset'],
  '原始值是报文位域中的取值，物理值是换算后的工程量；枚举信号的原始值对应下表中的文本含义。':
    ['dbc.formulaHint', 'The raw value is what the frame carries; the physical value is the engineering quantity. Enum raw values map to the texts below.'],
  '无匹配的报文或信号': ['dbc.noMatch', 'No matching message or signal'],
  清空搜索: ['dbc.clearSearch', 'Clear search'],
  '导入 .dbc 文件后即可在此查看报文与信号定义': ['dbc.importGuide', 'Import a .dbc file to browse its messages and signals here'],
  读取DBC详情失败: ['dbc.detailFailed', 'Failed to load the DBC detail'],
  刷新: ['dbc.refresh', 'Refresh'],
  删除DBC: ['dbc.delete', 'Delete DBC'],
  '删除后该文件的报文与信号定义会一并移除，且不可恢复。': ['dbc.deleteConfirm', 'Deleting removes this file with all of its messages and signals. This cannot be undone.'],
  已删除: ['dbc.deleted', 'Deleted'],
  删除失败: ['dbc.deleteFailed', 'Delete failed'],
  '该报文未定义信号': ['dbc.noSignals', 'This message defines no signals'],
  未指定: ['dbc.unspecified', 'Unspecified'],

  // ---- AI 助手：附件与 Skill ----
  DBC: ['tab.dbc', 'DBC'],
  '（附件 {name} 已导入 DBC 库）': ['ai.dbcAttachedHint', '(attachment {name} is now in the DBC library)'],
  'CAN DBC 解析': ['ai.dbcSkill', 'CAN DBC parser'],
  'DBC 解析': ['ai.dbcSkillShort', 'DBC parser'],
  已导入DBC库: ['ai.dbcAttached', 'In DBC library'],
  DBC已导入: ['ai.dbcImported', 'DBC imported'],
  '该 DBC 已存在（内容相同），已复用现有记录': ['ai.dbcDuplicate', 'This DBC already exists (identical content); reusing the existing record'],
  DBC导入失败: ['ai.dbcImportFailed', 'DBC import failed'],
  '已导入 {count} 个 DBC 文件': ['ai.dbcImportedCount', '{count} DBC file(s) imported'],

  // ---- AI 助手：生成用例的澄清 / 拒绝 / 来源 ----
  未生成用例: ['ai.dbcRefused', 'No test case generated'],
  选择目标报文: ['ai.dbcPickCandidate', 'Pick the target message'],
  '指令对应多个候选报文，请选择一个后重新生成。': ['ai.dbcAmbiguousHint', 'The instruction matches several messages. Pick one and generate again.'],
  用所选报文重新生成: ['ai.dbcRerun', 'Regenerate with the selected message'],
  用例依据: ['ai.dbcSource', 'Based on'],
  '与 DBC 定义不一致，需人工复核': ['ai.dbcWarnings', 'Conflicts with the DBC definition — review required'],
  来源文件: ['ai.dbcSourceFile', 'Source file'],
  报文ID: ['ai.dbcMessageId', 'Message id'],
  '尚未导入任何 DBC 文件': ['ai.dbcNoDbc', 'No DBC file imported yet'],
}
