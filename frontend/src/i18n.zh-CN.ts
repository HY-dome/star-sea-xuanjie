/** 简体中文界面文案。内部枚举、接口字段和数据库标识保持稳定。 */
export const zhCN = {
  app: { name: "星海玄界", subtitle: "沉浸式宇宙探索与模拟系统", online: "模拟系统运行中", settings: "设置" },
  navigation: { overview: "宇宙总览", layers: "十一层空间", bodies: "天体档案", simulation: "模拟实验室", ai: "人工智能控制中心" },
  modes: { hybrid: "双体系融合模式", real: "真实宇宙模式", fantasy: "玄界模式" },
  simulation: { paused: "已暂停", running: "运行中", continue: "继续运行", time: "模拟时间", speed: "运行速度", live: "实时场景引擎" },
  panels: { inspector: "对象信息", description: "对象描述", parameters: "模拟参数", openRecord: "查看对象档案" },
  data: { demo: "演示数据", pending: "等待校准", verified: "已核实", unconfirmed: "尚未确认" },
  controls: { search: "搜索", help: "帮助", close: "关闭", save: "保存", cancel: "取消" }
} as const

/** 将内部状态码转换为用户可读的中文；未知状态不擅自翻译或隐藏。 */
export const statusLabel: Record<string, string> = {
  PAUSED: "已暂停", STEP: "单步推进", SLOW: "慢速运行", NORMAL: "正常运行", FAST: "快速运行", BATCH: "批量推进", OBSERVE: "观察模式",
  UNCONFIRMED: "尚未确认", VERIFIED: "已核实", PENDING: "等待处理", REJECTED: "已驳回", APPROVED: "已批准",
  REAL: "真实宇宙模式", XUANJIE: "玄界模式", HYBRID: "双体系融合模式", CANON: "正式世界档案", SIMULATION: "模拟世界", AI_DRAFT: "人工智能生成草稿"
}
