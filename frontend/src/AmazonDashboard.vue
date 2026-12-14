<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { fetchWithDashboardAuth } from "./dashboardAuth"
import { loadDashboardRuntimeOnce } from "./dashboardRuntime"
import { markDashboardBoardFinished } from "./dashboardLoadOrder"
import DashboardState from "./DashboardState.vue"
const AmazonAdsCharts = defineAsyncComponent(() => import("./AmazonAdsCharts.vue"))
const AmazonPlanBoard = defineAsyncComponent(() => import("./AmazonPlanBoard.vue"))
const AmazonStrategyBoard = defineAsyncComponent(() => import("./AmazonStrategyBoard.vue"))

const apiBase = ref("")
const comparison = ref("周")
const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}` }
const toDate = (value) => {
  if (value instanceof Date) return new Date(value.getFullYear(), value.getMonth(), value.getDate())
  const [year, month, day] = String(value || "").split("-").map(Number)
  return year && month && day ? new Date(year, month - 1, day) : null
}
const formatDate = (value) => {
  const d = toDate(value) || new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`
}
const siteToday = ref(today())
const todayDate = () => toDate(siteToday.value) || toDate(today())
const startDate = ref(today())
const endDate = ref(today())
const site = ref(["美国"])
const selectedSeries = ref([])
const selectedProducts = ref([])
const rows = ref([])
const periods = ref([])
const previousRows = ref([])
const previousPeriods = ref([])
const currentDataQuality = ref(null)
const previousDataQuality = ref(null)
const showComparison = ref(false)
const loading = ref(true)
const error = ref("")
const currency = ref("original")
let currencyWasAutoSwitched = false
let dashboardRequestSeq = 0
let dateContextRequestSeq = 0
const currencyOptions = [
  { value: "original", label: "原币种" },
  { value: "USD", label: "美元 USD" },
  { value: "CNY", label: "人民币 CNY" },
  { value: "JPY", label: "日元 JPY" },
  { value: "EUR", label: "欧元 EUR" },
  { value: "GBP", label: "英镑 GBP" },
  { value: "CAD", label: "加元 CAD" },
  { value: "AUD", label: "澳元 AUD" },
  { value: "SEK", label: "瑞典克朗 SEK" },
  { value: "MXN", label: "墨西哥比索 MXN" },
  { value: "PLN", label: "波兰兹罗提 PLN" },
]
const expanded = ref(new Set())
const summaryOnly = ref(false)
const siteSummaryOnly = ref(false)
const modelSummaryOnly = ref(false)
watch(summaryOnly, (value) => {
  if (value && siteSummaryOnly.value) siteSummaryOnly.value = false
  if (value && modelSummaryOnly.value) modelSummaryOnly.value = false
})
watch(siteSummaryOnly, (value) => {
  if (value && summaryOnly.value) summaryOnly.value = false
  if (value && modelSummaryOnly.value) modelSummaryOnly.value = false
})
watch(modelSummaryOnly, (value) => {
  if (value && summaryOnly.value) summaryOnly.value = false
  if (value && siteSummaryOnly.value) siteSummaryOnly.value = false
})
const quickDatePreset = ref("previous-week")
const quickDateOptions = [
  { key: "today", label: "今日" },
  { key: "yesterday", label: "昨日" },
  { key: "previous-7", label: "前七天" },
  { key: "recent-7", label: "近七天" },
  { key: "previous-30", label: "前30天" },
  { key: "recent-30", label: "近30天" },
  { key: "this-week", label: "本周" },
  { key: "previous-week", label: "上周" },
  { key: "this-month", label: "本月" },
  { key: "previous-month", label: "上月" },
  { key: "this-year", label: "今年" },
  { key: "previous-year", label: "去年" },
]

const seriesOptions = ["TN10系列（主链接）汇总", "TN10系列（小链接）汇总", "TN20系列（主链接）汇总", "TN20系列（小链接）汇总", "TN20壳套"]
const productOptions = ["TN10-主链接-黑色", "TN10-主链接-银色", "TN10-主链接-橙色", "TN10-小链接-黑色", "TN10-小链接-银色", "TN10-小链接-橙色", "TN20-主链接-黑色", "TN20-主链接-银色", "TN20-主链接-红", "TN20-小链接-黑色", "TN20-小链接-银色", "TN20-小链接-樱桃红", "TN20壳套"]
const sites = ref(["美国"])
const siteOrder = ["美国", "日本", "德国", "英国", "法国", "加拿大", "澳洲", "西班牙", "意大利", "荷兰", "比利时", "墨西哥", "爱尔兰", "波兰", "瑞典"]

const fixedColumns = ref([
  { key: "period", label: "时间", width: 185 },
  { key: "site", label: "站点", width: 92 },
  { key: "series", label: "系列", width: 165 },
])
const dataColumns = ref([
  { key: "acoas", label: "ACoAS", width: 108, visible: true },
  { key: "ad_sales_share", label: "广告销量占比", width: 132, visible: true },
  { key: "ad_order_share", label: "广告订单占比", width: 132, visible: true },
  { key: "units", label: "销量", width: 92, visible: true },
  { key: "net_sales", label: "净销售额", width: 128, visible: true },
  { key: "orders", label: "订单量", width: 92, visible: true },
  { key: "b2b_units", label: "B2B销量", width: 100, visible: true },
  { key: "b2b_orders", label: "B2B订单量", width: 108, visible: true },
  { key: "ctr", label: "CTR", width: 92, visible: true },
  { key: "clicks", label: "点击", width: 92, visible: true },
  { key: "cpc", label: "CPC", width: 108, visible: true },
  { key: "cpo", label: "CPO", width: 108, visible: true },
  { key: "ad_cost", label: "广告花费", width: 128, visible: true },
  { key: "ad_cvr", label: "广告CVR", width: 108, visible: true },
  { key: "ad_units", label: "广告销量", width: 100, visible: true },
  { key: "ad_orders", label: "广告订单量", width: 108, visible: true },
  { key: "cvr", label: "CVR", width: 92, visible: true },
  { key: "acos", label: "ACOS", width: 100, visible: true },
  { key: "sessions", label: "Session", width: 132, visible: true },
])
const columnConfigOpen = ref(false)
const columnConfigPosition = ref({ top: 0, left: 0 })
const columnConfigButton = ref(null)
const visibleDataColumns = computed(() => dataColumns.value.filter((column) => column.visible))
const percentMetricKeys = new Set(["acoas", "ad_sales_share", "ad_order_share", "ctr", "ad_cvr", "cvr", "acos"])
const moneyMetricKeys = new Set(["net_sales", "cpc", "cpo", "ad_cost"])
const lowerIsBetterMetricKeys = new Set(["acoas", "ad_sales_share", "ad_order_share", "cpc", "cpo", "ad_cost", "acos"])
const adBreakdownMetricKeys = new Set(["clicks", "ad_cost", "ad_units", "ad_orders"])
const authoritativeBreakdownMetricKeys = new Set(["clicks", "ad_units", "ad_orders"])
const adBreakdownTypes = [
  { key: "sp", label: "SP" },
  { key: "sb", label: "SB" },
  { key: "sbv", label: "SBV" },
  { key: "sd", label: "SD" },
]
const adBreakdownMetricMap = {
  clicks: "clicks",
  ad_cost: "ad_cost",
  ad_units: "ad_units",
  ad_orders: "ad_orders",
}
const breakdownOpenKey = ref("")
const breakdownRow = ref(null)
const breakdownColumn = ref(null)
const breakdownPosition = ref({ top: 0, left: 0 })
const breakdownAnchor = ref(null)
const copiedProductKey = ref("")
const productTooltip = ref(null)
const copyMessage = ref("")
let copyMessageTimer = null
const selectedSiteLabel = computed(() => site.value.length ? site.value.join("、") : "全部站点")
const currencyLabel = computed(() => currencyOptions.find((item) => item.value === currency.value)?.label || currency.value)
const sortState = ref({ key: "", direction: "reset" })
const tableStyle = computed(() => ({
  "--amazon-period-width": `${fixedColumns.value[0].width}px`,
  "--amazon-site-width": `${fixedColumns.value[1].width}px`,
  "--amazon-series-width": `${fixedColumns.value[2].width}px`,
  "--amazon-table-min-width": `${fixedColumns.value.reduce((sum, column) => sum + column.width, 0) + visibleDataColumns.value.reduce((sum, column) => sum + column.width, 0)}px`,
}))
const columnStyle = (column) => ({ "--amazon-column-width": `${column.width}px` })
const columnStorageKey = "ideadock.amazon-dashboard.columns.v1"
const draggedColumnKey = ref("")
let resizeCleanup = null
const tableHeight = ref(null)
let breakdownCloseTimer = null

const displaySeries = (value) => ({
  "TN10系列（主链接）汇总": "TN10（主）",
  "TN10系列（小链接）汇总": "TN10（小）",
  "TN20系列（主链接）汇总": "TN20（主）",
  "TN20系列（小链接）汇总": "TN20（小）",
}[value] || value)
// 型号 = 系列名去掉“系列（主/小链接）汇总”后缀：TN10系列（主链接）汇总 → TN10；
// 没有该后缀的系列（如配件 TN20壳套）型号与系列同名，不会并入 TN20。
const seriesModel = (value) => {
  const name = String(value || "")
  return name.replace(/系列（(?:主|小)链接）汇总$/, "") || name
}
const displayProduct = (value) => String(value || "")
  .replace(/系列（主链接）汇总/g, "（主）")
  .replace(/系列（小链接）汇总/g, "（小）")
  .replace(/-主链接-/g, "-主-")
  .replace(/-小链接-/g, "-小-")
  .replace(/-黑色$/g, "-黑")
  .replace(/-银色$/g, "-银")
  .replace(/-橙色$/g, "-橙")
  .replace(/TN20-主-樱桃红$/g, "TN20-主-红")

function breakdownMetricValue(item, columnKey, typeKey) {
  const metricKey = adBreakdownMetricMap[columnKey]
  return item?.ad_breakdown?.[typeKey]?.[metricKey]
}

function breakdownTotal(item, columnKey) {
  if (!adBreakdownMetricKeys.has(columnKey) || !item?.ad_breakdown) return null
  if (!authoritativeBreakdownMetricKeys.has(columnKey)) return null
  const metricKey = adBreakdownMetricMap[columnKey]
  const values = adBreakdownTypes.map(({ key }) => item.ad_breakdown?.[key]?.[metricKey])
  // A partial typed matrix cannot replace the generic total: LingXing omits a
  // dimension rather than implying that it is zero. Keep the authoritative
  // total and let the popover show "—" for the missing ad type.
  if (values.length !== adBreakdownTypes.length || values.some((value) => value === undefined || value === null)) return null
  const typedTotal = values.reduce((sum, value) => sum + Number(value || 0), 0)
  const genericTotal = item?.[columnKey]
  if (typedTotal === 0 && Number(genericTotal || 0) !== 0) return null
  return typedTotal
}

function metricValue(item, columnKey) {
  const typedTotal = breakdownTotal(item, columnKey)
  return typedTotal == null ? item?.[columnKey] : typedTotal
}

function breakdownHasData(item) {
  return adBreakdownTypes.some(({ key }) => Object.values(item?.ad_breakdown?.[key] || {}).some((value) => Number(value || 0) !== 0))
}

function breakdownValue(item, columnKey, typeKey) {
  const value = breakdownMetricValue(item, columnKey, typeKey)
  if (value == null) return "—"
  return columnKey === "ad_cost" ? money(value, item?.currency) : number(value)
}

function breakdownKey(row, column) {
  return `${row.key}|${column.key}`
}

function showProductTooltip(row, event) {
  const rect = event.currentTarget.getBoundingClientRect()
  const width = 180
  const height = 32
  const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.left))
  const top = rect.top - height - 7 >= 8 ? rect.top - height - 7 : rect.bottom + 7
  productTooltip.value = { asin: row.metrics?.asin || "", top, left }
}

function hideProductTooltip() {
  productTooltip.value = null
}

function updateBreakdownPosition() {
  if (!breakdownAnchor.value) return
  const rect = breakdownAnchor.value.getBoundingClientRect()
  const width = 170
  const gap = 8
  const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width))
  const top = rect.top >= 178 ? rect.top - 178 : rect.bottom + gap
  breakdownPosition.value = { top: Math.max(8, top), left }
}

function openBreakdown(row, column, event) {
  if (breakdownCloseTimer) window.clearTimeout(breakdownCloseTimer)
  breakdownOpenKey.value = breakdownKey(row, column)
  breakdownRow.value = row
  breakdownColumn.value = column
  breakdownAnchor.value = event?.currentTarget || null
  requestAnimationFrame(updateBreakdownPosition)
}

function scheduleCloseBreakdown() {
  if (breakdownCloseTimer) window.clearTimeout(breakdownCloseTimer)
  breakdownCloseTimer = window.setTimeout(() => {
    breakdownOpenKey.value = ""
    breakdownRow.value = null
    breakdownColumn.value = null
    breakdownAnchor.value = null
  }, 140)
}

function keepBreakdownOpen() {
  if (breakdownCloseTimer) window.clearTimeout(breakdownCloseTimer)
}

function toggleBreakdown(row, column, event) {
  const key = breakdownKey(row, column)
  if (breakdownOpenKey.value === key) {
    scheduleCloseBreakdown()
    return
  }
  openBreakdown(row, column, event)
}

function amazonDomain(siteCode) {
  return {
    US: "www.amazon.com",
    JP: "www.amazon.co.jp",
    UK: "www.amazon.co.uk",
    DE: "www.amazon.de",
    FR: "www.amazon.fr",
    IT: "www.amazon.it",
    ES: "www.amazon.es",
    CA: "www.amazon.ca",
    AU: "www.amazon.com.au",
  }[siteCode] || "www.amazon.com"
}

async function copyProductLink(row) {
  const asins = String(row.metrics?.asin || "").split(",").map((value) => value.trim()).filter(Boolean)
  if (!asins.length) {
    copyMessage.value = "当前产品没有可复制的 ASIN 链接"
    return
  }
  const siteCode = row.metrics?.site_code || row.site_code || ({ 美国: "US", 日本: "JP", 英国: "UK", 德国: "DE", 法国: "FR", 意大利: "IT", 西班牙: "ES", 加拿大: "CA", 澳大利亚: "AU" }[row.site] || "US")
  const text = asins.map((asin) => `https://${amazonDomain(siteCode)}/dp/${asin}`).join("\n")
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const input = document.createElement("textarea")
      input.value = text
      input.setAttribute("readonly", "")
      input.style.position = "fixed"
      input.style.opacity = "0"
      document.body.appendChild(input)
      input.select()
      document.execCommand("copy")
      input.remove()
    }
    copiedProductKey.value = row.key
    copyMessage.value = "已复制对应URL"
    if (copyMessageTimer) window.clearTimeout(copyMessageTimer)
    copyMessageTimer = window.setTimeout(() => {
      if (copiedProductKey.value === row.key) copiedProductKey.value = ""
      if (copyMessage.value) copyMessage.value = ""
      copyMessageTimer = null
    }, 1000)
  } catch {
    copyMessage.value = "复制失败，请检查浏览器剪贴板权限"
  }
}

const number = (v) => v == null ? "—" : new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(Number(v || 0))
const money = (v, c = currency.value) => {
  if (v == null) return "—"
  const currencyCode = String(c || "USD").toUpperCase()
  if (currencyCode === "MIXED") return "币种混合"
  try {
    return new Intl.NumberFormat("zh-CN", { style: "currency", currency: currencyCode, maximumFractionDigits: 2 }).format(Number(v || 0))
  } catch {
    return "—"
  }
}
const percent = (v) => v == null ? "—" : `${(Number(v) * 100).toFixed(2)}%`
const normalize = (v) => v
  .replace(/-黑$/, "-黑色")
  .replace(/-银$/, "-银色")
  .replace(/-橙$/, "-橙色")
  .replace(/-主-红$/, "-主链接-红")
  .replace(/-小-樱桃红$/, "-小链接-樱桃红")

function monthEnd(value) {
  const d = toDate(value)
  return d ? new Date(d.getFullYear(), d.getMonth() + 1, 0) : null
}

function isAllowedDate(value, field) {
  const d = toDate(value)
  const today = todayDate()
  if (!d || !today || d > today) return false
  const other = toDate(field === "start" ? endDate.value : startDate.value)
  return field === "start" ? !other || d <= other : !other || d >= other
}

function dateDisabled(date, field) {
  return !isAllowedDate(date, field)
}

function normalizeDateRange() {
  let start = toDate(startDate.value) || todayDate()
  let end = toDate(endDate.value) || todayDate()
  const today = todayDate()
  if (start > today) start = today
  if (end > today) end = today
  // Daily, weekly, and monthly filters all keep manually selected boundaries.
  // The backend clips the first and last natural periods to this range.
  if (start > end) {
    end = start
  }
  startDate.value = formatDate(start)
  endDate.value = formatDate(end)
}

function handleComparisonChange() {
  quickDatePreset.value = ""
  normalizeDateRange()
  load()
}

function handleDateChange() {
  quickDatePreset.value = ""
  if (!startDate.value || !endDate.value || startDate.value > endDate.value) {
    error.value = "开始日期必须早于或等于结束日期"
    return
  }
  error.value = ""
  load()
}

function addDays(value, amount) {
  const result = toDate(value) || todayDate()
  result.setDate(result.getDate() + amount)
  return result
}

function weekStart(value) {
  const result = toDate(value) || todayDate()
  result.setDate(result.getDate() - ((result.getDay() + 6) % 7))
  return result
}

function quickDateRange(key) {
  const current = todayDate()
  const currentWeekStart = weekStart(current)
  const currentMonthStart = new Date(current.getFullYear(), current.getMonth(), 1)
  if (key === "today") return [current, current]
  if (key === "yesterday") return [addDays(current, -1), addDays(current, -1)]
  if (key === "previous-7") return [addDays(current, -7), addDays(current, -1)]
  if (key === "recent-7") return [addDays(current, -6), current]
  if (key === "previous-30") return [addDays(current, -30), addDays(current, -1)]
  if (key === "recent-30") return [addDays(current, -29), current]
  if (key === "this-week") return [currentWeekStart, current]
  if (key === "previous-week") return [addDays(currentWeekStart, -7), addDays(currentWeekStart, -1)]
  if (key === "this-month") return [currentMonthStart, current]
  if (key === "previous-month") {
    const previousStart = new Date(current.getFullYear(), current.getMonth() - 1, 1)
    return [previousStart, monthEnd(previousStart)]
  }
  if (key === "this-year") return [new Date(current.getFullYear(), 0, 1), current]
  if (key === "previous-year") return [new Date(current.getFullYear() - 1, 0, 1), new Date(current.getFullYear() - 1, 11, 31)]
  return [current, current]
}

function selectQuickDate(key) {
  const [start, end] = quickDateRange(key)
  startDate.value = formatDate(start)
  endDate.value = formatDate(end)
  quickDatePreset.value = key
  error.value = ""
  load()
}

function selectOnlySeries(value) {
  selectedSeries.value = [value]
  load()
}

function selectOnlyProduct(value) {
  selectedProducts.value = [value]
  load()
}

function selectOnlySite(value) {
  site.value = [value]
  handleSiteChange()
}

const showSiteSummary = computed(() => siteSummaryOnly.value && !summaryOnly.value && !modelSummaryOnly.value)
const showModelSummary = computed(() => modelSummaryOnly.value && !summaryOnly.value && !siteSummaryOnly.value)
const showPeriodTotals = computed(() => summaryOnly.value || (!siteSummaryOnly.value && !modelSummaryOnly.value && selectedSeries.value.length !== 1 && (site.value.length <= 1 || currency.value !== "original")))

function rowHasMetricData(metrics) {
  return dataColumns.value.some((column) => {
    const value = metricValue(metrics, column.key)
    if (value == null || value === "") return false
    const numericValue = Number(value)
    return Number.isFinite(numericValue) ? numericValue !== 0 : true
  })
}

const displayRows = computed(() => {
  const chronologicalPeriods = [...periods.value].sort((left, right) => String(left.start).localeCompare(String(right.start)))
  const chronologicalPreviousPeriods = [...previousPeriods.value].sort((left, right) => String(left.start).localeCompare(String(right.start)))
  const previousIndexByLabel = new Map(chronologicalPreviousPeriods.map((period, index) => [period.label, index]))
  const periodIndexByLabel = new Map(chronologicalPeriods.map((period, index) => [period.label, index]))
  const previousDetailsByIndex = new Map()
  for (const row of previousRows.value) {
    const periodIndex = previousIndexByLabel.get(row.period)
    if (periodIndex == null) continue
    if (!previousDetailsByIndex.has(periodIndex)) previousDetailsByIndex.set(periodIndex, [])
    previousDetailsByIndex.get(periodIndex).push(row)
  }
  const previousDetailByKey = new Map()
  const previousSeriesByKey = new Map()
  const normalizeSite = (item) => item.site || (site.value.length === 1 ? site.value[0] : "")
  const previousSiteByKey = new Map()
  for (const [periodIndex, details] of previousDetailsByIndex) {
    const previousSiteDetails = new Map()
    for (const item of details) {
      const previousSite = normalizeSite(item)
      previousDetailByKey.set(`${periodIndex}|${previousSite}|${item.series}|${item.product}`, item)
      if (!previousSiteDetails.has(previousSite)) previousSiteDetails.set(previousSite, [])
      previousSiteDetails.get(previousSite).push(item)
    }
    for (const [previousSite, siteDetails] of previousSiteDetails) {
      for (const seriesName of new Set(siteDetails.map((item) => item.series))) {
        previousSeriesByKey.set(`${periodIndex}|${previousSite}|${seriesName}`, siteDetails.filter((item) => item.series === seriesName))
      }
      previousSiteByKey.set(`${periodIndex}|${previousSite}`, siteDetails)
    }
  }
  const grouped = new Map()
  const rangeDetails = []
  for (const row of rows.value) {
    // Older deployed backends do not return the new site field.  Preserve a
    // useful single-site local preview until that backend is redeployed.
    const rowSite = row.site || (site.value.length === 1 ? site.value[0] : "")
    if (!grouped.has(row.period)) grouped.set(row.period, new Map())
    const siteMap = grouped.get(row.period)
    if (!siteMap.has(rowSite)) siteMap.set(rowSite, new Map())
    const seriesMap = siteMap.get(rowSite)
    if (!seriesMap.has(row.series)) seriesMap.set(row.series, [])
    seriesMap.get(row.series).push(row)
  }
  const result = []
  const orderedPeriods = [...chronologicalPeriods].reverse()
  const visibleSites = site.value.length ? site.value : sites.value
  const visibleSeries = selectedSeries.value.length ? selectedSeries.value : seriesOptions
  // 型号顺序沿用系列顺序：TN10（主）→ TN10（小）→ TN20（主）… 去重后得到 TN10 → TN20
  const modelOrder = [...new Set(visibleSeries.map((item) => seriesModel(item)))]
  for (const periodInfo of orderedPeriods) {
    const period = periodInfo.label
    const siteMap = grouped.get(period) || new Map()
    const periodRows = []
    const periodDetails = []
    const siteSummaryRows = []
    for (const siteName of visibleSites) {
      const seriesMap = siteMap.get(siteName) || new Map()
      if (showModelSummary.value) {
        const siteDetails = [...seriesMap.values()].flat()
        if (!siteDetails.length) continue
        rangeDetails.push(...siteDetails)
        const periodIndex = periodIndexByLabel.get(period)
        const previousSiteRows = previousSiteByKey.get(`${periodIndex}|${siteName}`) || []
        const detailsByModel = new Map()
        for (const item of siteDetails) {
          const model = seriesModel(item.series)
          if (!detailsByModel.has(model)) detailsByModel.set(model, [])
          detailsByModel.get(model).push(item)
        }
        const previousByModel = new Map()
        for (const item of previousSiteRows) {
          const model = seriesModel(item.series)
          if (!previousByModel.has(model)) previousByModel.set(model, [])
          previousByModel.get(model).push(item)
        }
        for (const model of modelOrder) {
          const modelDetails = detailsByModel.get(model)
          if (!modelDetails) continue
          siteSummaryRows.push({
            type: "model-total",
            key: `${period}|model|${siteName}|${model}`,
            period,
            site: siteName,
            series: model,
            orderIndex: visibleSites.indexOf(siteName) * 1000 + modelOrder.indexOf(model),
            metrics: aggregate(modelDetails),
            previousMetrics: showComparison.value ? aggregate(previousByModel.get(model) || []) : null,
          })
        }
        continue
      }
      if (showSiteSummary.value) {
        const siteDetails = [...seriesMap.values()].flat()
        if (!siteDetails.length) continue
        rangeDetails.push(...siteDetails)
        const periodIndex = periodIndexByLabel.get(period)
        const previousSiteRows = previousSiteByKey.get(`${periodIndex}|${siteName}`) || []
        siteSummaryRows.push({
          type: "site-total",
          key: `${period}|site|${siteName}`,
          period,
          site: siteName,
          series: "站点汇总",
          orderIndex: visibleSites.indexOf(siteName),
          metrics: aggregate(siteDetails),
          previousMetrics: showComparison.value ? aggregate(previousSiteRows) : null,
        })
        continue
      }
      const seriesItems = visibleSeries.map((series, index) => ({
        series,
        index,
        detail: seriesMap.get(series) || [],
      }))
      if (sortState.value.direction !== "reset") {
        seriesItems.sort((left, right) => compareSortable(
          aggregate(left.detail)[sortState.value.key],
          aggregate(right.detail)[sortState.value.key],
          sortState.value.direction,
          left.index,
          right.index,
        ))
      }
      for (const { series, detail } of seriesItems) {
        const orderedDetails = sortState.value.direction === "reset"
          ? [...detail].sort((left, right) => compareSortable(left.units, right.units, "desc", detail.indexOf(left), detail.indexOf(right)))
          : [...detail].sort((left, right) => compareSortable(
            left[sortState.value.key],
            right[sortState.value.key],
            sortState.value.direction,
            detail.indexOf(left),
            detail.indexOf(right),
          ))
        periodDetails.push(...orderedDetails)
        rangeDetails.push(...orderedDetails)
        const key = `${period}|${siteName}|${series}`
        const periodIndex = periodIndexByLabel.get(period)
        const previousSeriesRows = previousSeriesByKey.get(`${periodIndex}|${siteName}|${series}`) || []
        periodRows.push({ type: "group", key, period, site: siteName, series, detail: orderedDetails, expanded: expanded.value.has(key), metrics: aggregate(orderedDetails), previousMetrics: showComparison.value ? aggregate(previousSeriesRows) : null })
        if (expanded.value.has(key)) orderedDetails.forEach((item) => {
          const previousItem = previousDetailByKey.get(`${periodIndex}|${item.site}|${item.series}|${item.product}`)
          periodRows.push({ type: "detail", key: `${key}|${item.product}`, period, site: siteName, series, product: item.product, metrics: item, previousMetrics: showComparison.value && previousItem ? previousItem : null })
        })
      }
    }
    if ((showSiteSummary.value || showModelSummary.value) && sortState.value.direction !== "reset") {
      siteSummaryRows.sort((left, right) => compareSortable(
        left.metrics[sortState.value.key],
        right.metrics[sortState.value.key],
        sortState.value.direction,
        left.orderIndex,
        right.orderIndex,
      ))
    }
    if (siteSummaryRows.length) periodRows.push(...siteSummaryRows)
    if (showPeriodTotals.value) {
      const periodIndex = periodIndexByLabel.get(period)
      const previousPeriodRows = previousDetailsByIndex.get(periodIndex) || []
      periodRows.push({ type: "period-total", key: `${period}|total`, period, site: "", series: comparison.value === "自定义" ? "所选区间汇总" : `${comparison.value}汇总`, metrics: aggregate(periodDetails), previousMetrics: showComparison.value ? aggregate(previousPeriodRows) : null })
    }
    result.push(...periodRows.filter((row) => rowHasMetricData(row.metrics)))
  }
  // 按站点汇总且出现多个站点时，底部补一行跨站点的总体汇总；日维度沿用“上述日期汇总”。
  const siteTotalSites = new Set(result.filter((row) => row.type === "site-total").map((row) => row.site))
  const showSiteRangeTotal = showSiteSummary.value && comparison.value !== "日" && siteTotalSites.size > 1
  const modelTotalModels = new Set(result.filter((row) => row.type === "model-total").map((row) => row.series))
  const showModelRangeTotal = showModelSummary.value && comparison.value !== "日" && modelTotalModels.size > 1
  if (comparison.value === "日" || showSiteRangeTotal || showModelRangeTotal) {
    const previousRangeDetails = [...previousDetailsByIndex.values()].flat()
    const rangeMetrics = aggregate(rangeDetails)
    if (rowHasMetricData(rangeMetrics)) {
      result.push({
        type: "range-total",
        key: showSiteRangeTotal ? "selected-periods|sites|total" : showModelRangeTotal ? "selected-periods|models|total" : "selected-days|total",
        period: "",
        site: "",
        series: showSiteRangeTotal ? "全部站点汇总" : showModelRangeTotal ? "全部型号汇总" : "上述日期汇总",
        metrics: rangeMetrics,
        previousMetrics: showComparison.value ? aggregate(previousRangeDetails) : null,
      })
    }
  }
  const summaryRows = summaryOnly.value
    ? result.filter((row) => row.type === "period-total" || row.type === "range-total")
    : siteSummaryOnly.value
      ? result.filter((row) => row.type === "site-total" || row.type === "range-total")
      : modelSummaryOnly.value
        ? result.filter((row) => row.type === "model-total" || row.type === "range-total")
        : result
  const displayedPeriods = new Set()
  for (const row of summaryRows) {
    row.periodFirst = !displayedPeriods.has(row.period)
    displayedPeriods.add(row.period)
  }
  return summaryRows
})

function compareSortable(left, right, direction, leftIndex, rightIndex) {
  const leftMissing = left == null || Number.isNaN(Number(left))
  const rightMissing = right == null || Number.isNaN(Number(right))
  if (leftMissing || rightMissing) {
    if (leftMissing && rightMissing) return leftIndex - rightIndex
    return leftMissing ? 1 : -1
  }
  const difference = Number(left) - Number(right)
  return difference === 0 ? leftIndex - rightIndex : direction === "desc" ? -difference : difference
}

function cycleSort(column) {
  if (sortState.value.key !== column.key) {
    sortState.value = { key: column.key, direction: "desc" }
  } else if (sortState.value.direction === "desc") {
    sortState.value = { key: column.key, direction: "asc" }
  } else {
    sortState.value = { key: "", direction: "reset" }
  }
}

function aggregate(items) {
  const currencies = [...new Set(items.map((item) => item.currency).filter((value) => value && value !== "original"))]
  const mixedCurrency = currencies.length > 1
  const aggregateCurrency = mixedCurrency ? "MIXED" : currencies.length === 1 ? currencies[0] : (currency.value !== "original" ? currency.value : "USD")
  const out = { currency: aggregateCurrency }
  const moneyKeys = new Set(["net_sales", "ad_sales", "ad_cost"])
  for (const item of items) {
    for (const key of ["units", "net_sales", "orders", "b2b_units", "b2b_orders", "impressions", "clicks", "ad_sales", "ad_cost", "ad_units", "ad_orders", "sessions"]) {
      if (mixedCurrency && moneyKeys.has(key)) continue
      const value = metricValue(item, key)
      if (value != null) out[key] = (out[key] || 0) + Number(value)
    }
    if (item.ad_breakdown) {
        out.ad_breakdown ||= {}
        for (const { key: typeKey } of adBreakdownTypes) {
          out.ad_breakdown[typeKey] ||= {}
          for (const metricKey of ["impressions", "clicks", "ad_cost", "ad_units", "ad_orders"]) {
            if (mixedCurrency && metricKey === "ad_cost") continue
            const value = item.ad_breakdown[typeKey]?.[metricKey]
          if (value != null) out.ad_breakdown[typeKey][metricKey] = (out.ad_breakdown[typeKey][metricKey] || 0) + Number(value)
        }
      }
    }
  }
  out.acoas = out.net_sales && out.ad_cost != null ? out.ad_cost / out.net_sales : null
  out.ad_sales_share = out.units && out.ad_units != null ? out.ad_units / out.units : null
  out.ad_order_share = out.orders && out.ad_orders != null ? out.ad_orders / out.orders : null
  out.cpo = out.ad_orders && out.ad_cost != null ? out.ad_cost / out.ad_orders : null
  const weighted = (metric, weight) => {
    let numerator = 0
    let denominator = 0
    for (const item of items) {
      if (item[metric] != null && item[weight] != null && Number(item[weight]) > 0) {
        numerator += Number(item[metric]) * Number(item[weight])
        denominator += Number(item[weight])
      }
    }
    return denominator ? numerator / denominator : null
  }
  out.ctr = weighted("ctr", "impressions")
  out.cpc = mixedCurrency ? null : weighted("cpc", "clicks")
  out.ad_cvr = weighted("ad_cvr", "clicks")
  out.cvr = out.orders != null && out.sessions != null && out.sessions !== 0
    ? out.orders / out.sessions
    : null
  out.acos = mixedCurrency ? null : weighted("acos", "ad_sales")
  return out
}

function cells(item) {
  return visibleDataColumns.value.map((column) => cellValue(item, column))
}

function cellValue(item, column) {
  const value = metricValue(item, column.key)
  if (percentMetricKeys.has(column.key)) return percent(value)
  if (moneyMetricKeys.has(column.key)) return money(value, item.currency)
  return number(value)
}

function formatSignedNumber(value) {
  const numericValue = Number(value || 0)
  const formatted = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(Math.abs(numericValue))
  return `${numericValue > 0 ? "+" : numericValue < 0 ? "-" : ""}${formatted}`
}

function periodComparison(row, column) {
  if (!showComparison.value || !row.previousMetrics) return null
  const current = metricValue(row.metrics, column.key)
  const previous = metricValue(row.previousMetrics, column.key)
  if (current == null || previous == null || !Number.isFinite(Number(current)) || !Number.isFinite(Number(previous))) {
    return { status: "gray", text: "—" }
  }
  const difference = Number(current) - Number(previous)
  if (!Number.isFinite(difference)) return { status: "gray", text: "—" }
  let text
  if (percentMetricKeys.has(column.key)) {
    text = `${difference > 0 ? "+" : difference < 0 ? "-" : ""}${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(Math.abs(difference * 100))}%`
  } else if (moneyMetricKeys.has(column.key)) {
    text = `${difference < 0 ? "-" : difference > 0 ? "+" : ""}${money(Math.abs(difference), row.metrics?.currency)}`
  } else {
    text = formatSignedNumber(difference)
  }
  const improved = lowerIsBetterMetricKeys.has(column.key) ? difference < 0 : difference > 0
  const declined = lowerIsBetterMetricKeys.has(column.key) ? difference > 0 : difference < 0
  return { status: improved ? "red" : declined ? "green" : "gray", text }
 }

function updateColumnConfigPosition() { const rect = columnConfigButton.value?.getBoundingClientRect(); if (rect) columnConfigPosition.value = { top: rect.bottom + 8, left: Math.max(8, rect.right - 240) } }
function toggleColumnConfig() { columnConfigOpen.value = !columnConfigOpen.value; if (columnConfigOpen.value) requestAnimationFrame(updateColumnConfigPosition) }
function toggleColumn(column) {
  column.visible = !column.visible
}

function loadColumnPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(columnStorageKey) || "null")
    if (!saved) return
    const savedColumns = saved.columns || saved
    const savedOrder = Array.isArray(saved.order) ? saved.order : []
    if (savedOrder.length) {
      dataColumns.value.sort((left, right) => {
        const leftIndex = savedOrder.indexOf(left.key)
        const rightIndex = savedOrder.indexOf(right.key)
        return (leftIndex < 0 ? savedOrder.length : leftIndex) - (rightIndex < 0 ? savedOrder.length : rightIndex)
      })
    }
    for (const column of [...fixedColumns.value, ...dataColumns.value]) {
      const preference = savedColumns[column.key]
      if (!preference) continue
      if (Number.isFinite(Number(preference.width))) column.width = Math.max(72, Math.min(360, Number(preference.width)))
      if (column.visible !== undefined && typeof preference.visible === "boolean") column.visible = preference.visible
    }
  } catch {}
}

function saveColumnPreferences() {
  try {
    const columns = Object.fromEntries([...fixedColumns.value, ...dataColumns.value].map((column) => [column.key, { width: column.width, visible: column.visible }]))
    localStorage.setItem(columnStorageKey, JSON.stringify({ order: dataColumns.value.map((column) => column.key), columns }))
  } catch {}
}

function startColumnDrag(event, column) {
  draggedColumnKey.value = column.key
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = "move"
    event.dataTransfer.setData("text/plain", column.key)
  }
}

function dropColumn(event, targetColumn) {
  event.preventDefault()
  const sourceKey = draggedColumnKey.value || event.dataTransfer?.getData("text/plain")
  if (!sourceKey || sourceKey === targetColumn.key) return
  const sourceIndex = dataColumns.value.findIndex((column) => column.key === sourceKey)
  const targetIndex = dataColumns.value.findIndex((column) => column.key === targetColumn.key)
  if (sourceIndex < 0 || targetIndex < 0) return
  const [moved] = dataColumns.value.splice(sourceIndex, 1)
  dataColumns.value.splice(targetIndex, 0, moved)
  saveColumnPreferences()
  draggedColumnKey.value = ""
}

function endColumnDrag() {
  draggedColumnKey.value = ""
}

function startResize(event, column) {
  event.preventDefault()
  event.stopPropagation()
  resizeCleanup?.()
  const startX = event.clientX
  const startWidth = column.width
  const move = (moveEvent) => {
    column.width = Math.max(72, Math.min(360, Math.round(startWidth + moveEvent.clientX - startX)))
  }
  const stop = () => {
    window.removeEventListener("pointermove", move)
    window.removeEventListener("pointerup", stop)
    document.body.classList.remove("resizing-amazon-column")
    resizeCleanup = null
    saveColumnPreferences()
  }
  resizeCleanup = stop
  document.body.classList.add("resizing-amazon-column")
  window.addEventListener("pointermove", move)
  window.addEventListener("pointerup", stop, { once: true })
}

function startTableResize(event) {
  event.preventDefault()
  event.stopPropagation()
  resizeCleanup?.()
  const wrap = event.currentTarget?.previousElementSibling
  const startY = event.clientY
  const startHeight = tableHeight.value || Math.max(280, wrap?.getBoundingClientRect().height || 520)
  const move = (moveEvent) => {
    // 上限按两倍窗口高度：多站点 + 环比 + 站点汇总时十几行也能一屏放下，超出窗口的部分靠页面滚动
    const maxHeight = Math.max(window.innerHeight - 80, window.innerHeight * 2)
    tableHeight.value = Math.max(220, Math.min(maxHeight, Math.round(startHeight + moveEvent.clientY - startY)))
  }
  const stop = () => {
    window.removeEventListener("pointermove", move)
    window.removeEventListener("pointerup", stop)
    document.body.classList.remove("resizing-amazon-table")
    resizeCleanup = null
    saveColumnPreferences()
  }
  resizeCleanup = stop
  document.body.classList.add("resizing-amazon-table")
  window.addEventListener("pointermove", move)
  window.addEventListener("pointerup", stop, { once: true })
}

function toggle(row) {
  const next = new Set(expanded.value)
  next.has(row.key) ? next.delete(row.key) : next.add(row.key)
  expanded.value = next
}

async function refreshData() {
  if (loading.value) return
  await load(true)
}

async function loadRuntime() {
  await fetch("./ideadock.verify.json", { cache: "no-store" }).catch(() => null)
  try {
    apiBase.value = (await loadDashboardRuntimeOnce()).backendBaseUrl
  } catch (error) {
    apiBase.value = ""
    error.value = "看板运行配置缺失或无效，请重新发布前端并确认后端部署状态。"
  }
}

async function loadDateContext() {
  const requestSeq = ++dateContextRequestSeq
  try {
    const query = new URLSearchParams()
    site.value.forEach((siteName) => query.append("site", siteName))
    const response = await fetchWithDashboardAuth(`${apiBase.value}/api/amazon/date-context?${query}`)
    const data = await response.json()
    if (requestSeq !== dateContextRequestSeq) return
    if (response.ok && data.today) siteToday.value = data.today
  } catch {}
}

function shiftDate(value, days) {
  const result = toDate(value) || todayDate()
  result.setDate(result.getDate() + days)
  return formatDate(result)
}

function shiftCalendarMonth(value, amount) {
  const source = toDate(value) || todayDate()
  const monthIndex = source.getFullYear() * 12 + source.getMonth() + amount
  const year = Math.floor(monthIndex / 12)
  const month = ((monthIndex % 12) + 12) % 12
  const lastDay = new Date(year, month + 1, 0).getDate()
  return new Date(year, month, Math.min(source.getDate(), lastDay))
}

function previousComparisonRange() {
  const start = toDate(startDate.value) || todayDate()
  const end = toDate(endDate.value) || todayDate()
  if (comparison.value === "月") {
    // Monthly rows are paired by their period index in the table. Shift the
    // whole selected range one calendar month so each month compares with its
    // immediately preceding month, even when several months are selected.
    return [formatDate(shiftCalendarMonth(start, -1)), formatDate(shiftCalendarMonth(end, -1))]
  }
  const rangeDays = (end - start) / 86400000
  return [shiftDate(startDate.value, -(rangeDays + 1)), shiftDate(endDate.value, -(rangeDays + 1))]
}

async function fetchDashboardData(rangeStart, rangeEnd, forceRefresh = false) {
  const query = new URLSearchParams({ comparison: comparison.value, start_date: rangeStart, end_date: rangeEnd, currency: currency.value })
  site.value.forEach((siteName) => query.append("site", siteName))
  if (forceRefresh) query.set("refresh", "true")
  selectedSeries.value.forEach((v) => query.append("series", v))
  selectedProducts.value.forEach((v) => query.append("products", normalize(v)))
  const response = await fetchWithDashboardAuth(`${apiBase.value}/api/amazon/dashboard?${query}`)
  const raw = await response.text()
  let data = {}
  try { data = raw ? JSON.parse(raw) : {} } catch { throw new Error(raw || `HTTP ${response.status}`) }
  if (!response.ok) {
    // FastAPI validation errors arrive as an array of {loc, msg}; surface the messages instead of "[object Object]".
    const detail = Array.isArray(data.detail) ? data.detail.map((item) => item?.msg || JSON.stringify(item)).join("；") : data.detail
    throw new Error(detail || `HTTP ${response.status}`)
  }
  return data
}

async function load(forceRefresh = false) {
  if (!startDate.value || !endDate.value || startDate.value > endDate.value) { error.value = "请选择有效日期范围"; return }
  const requestSeq = ++dashboardRequestSeq
  loading.value = true; error.value = ""
  try {
    const [previousStart, previousEnd] = previousComparisonRange()
    // Fetch both scopes before updating visible state. Assigning the current
    // rows first and the comparison rows later used to briefly pair new rows
    // with stale previous-period rows when filters changed quickly.
    const [data, previousData] = await Promise.all([
      fetchDashboardData(startDate.value, endDate.value, forceRefresh),
      showComparison.value
        ? fetchDashboardData(previousStart, previousEnd, forceRefresh)
        : Promise.resolve(null),
    ])
    if (requestSeq !== dashboardRequestSeq) return
    rows.value = data.rows || []
    periods.value = data.periods || []
    previousRows.value = showComparison.value ? (previousData?.rows || []) : []
    previousPeriods.value = showComparison.value ? (previousData?.periods || []) : []
    currentDataQuality.value = data.data_quality || null
    previousDataQuality.value = showComparison.value ? (previousData?.data_quality || null) : null
    expanded.value = new Set()
  } catch (e) {
    if (requestSeq !== dashboardRequestSeq) return
    error.value = e.message || "数据加载失败"
  } finally {
    if (requestSeq === dashboardRequestSeq) {
      loading.value = false
      markDashboardBoardFinished("summary")
    }
  }
}

const isDegradedQuality = (quality) => Boolean(
  quality?.degraded || (
    quality?.source === "openapi_fallback" &&
    quality?.complete === false
  )
)

const dataQualityNotice = computed(() => {
  const degradedScopes = []
  if (isDegradedQuality(currentDataQuality.value)) degradedScopes.push("当前周期")
  if (showComparison.value && isDegradedQuality(previousDataQuality.value)) degradedScopes.push("环比上一周期")
  if (!degradedScopes.length) return ""
  const notice = currentDataQuality.value?.notice || previousDataQuality.value?.notice
  return `${degradedScopes.join("、")}：${notice || "当前展示 OpenAPI 降级数据；部分指标口径可能不同，SP/SB/SBV/SD 明细可能缺失。"}`
})

async function handleSiteChange() {
  if (!site.value.length && sites.value.length) site.value = [sites.value[0]]
  if (site.value.length > 1 && currency.value === "original") {
    currency.value = "USD"
    currencyWasAutoSwitched = true
  } else if (site.value.length === 1 && currencyWasAutoSwitched && currency.value === "USD") {
    currency.value = "original"
    currencyWasAutoSwitched = false
  }
  await loadDateContext()
  if (quickDatePreset.value) {
    const [start, end] = quickDateRange(quickDatePreset.value)
    startDate.value = formatDate(start)
    endDate.value = formatDate(end)
  }
  normalizeDateRange()
  load()
}
async function handleCurrencyChange() {
  await load()
}
async function loadSites() {
  try {
    const response = await fetchWithDashboardAuth(`${apiBase.value}/api/amazon/stores`)
    const data = await response.json()
    const values = (data.stores || []).filter((x) => x.status === 1).map((x) => x.country).filter(Boolean)
    sites.value = [...new Set([...siteOrder, ...values])].sort((left, right) => (siteOrder.indexOf(left) < 0 ? 999 : siteOrder.indexOf(left)) - (siteOrder.indexOf(right) < 0 ? 999 : siteOrder.indexOf(right)) || left.localeCompare(right, "zh-CN"))
    site.value = site.value.filter((siteName) => sites.value.includes(siteName))
    if (!site.value.length) site.value = ["美国"]
  } catch {}
}
watch([fixedColumns, dataColumns], saveColumnPreferences, { deep: true })
onMounted(async () => {
  window.addEventListener("scroll", updateColumnConfigPosition, true); window.addEventListener("resize", updateColumnConfigPosition)
  window.addEventListener("scroll", updateBreakdownPosition, true)
  window.addEventListener("resize", updateBreakdownPosition)
  loadColumnPreferences()
  await loadRuntime()
  if (!apiBase.value) {
    loading.value = false
    return
  }
  await loadSites()
  await loadDateContext()
  const [start, end] = quickDateRange("previous-week")
  startDate.value = formatDate(start)
  endDate.value = formatDate(end)
  quickDatePreset.value = "previous-week"
  await load()
})
onBeforeUnmount(() => {
  window.removeEventListener("scroll", updateColumnConfigPosition, true); window.removeEventListener("resize", updateColumnConfigPosition)
  resizeCleanup?.()
  window.removeEventListener("scroll", updateBreakdownPosition, true)
  window.removeEventListener("resize", updateBreakdownPosition)
  if (breakdownCloseTimer) window.clearTimeout(breakdownCloseTimer)
  if (copyMessageTimer) window.clearTimeout(copyMessageTimer)
})
</script>

<template>
  <div class="amazon-page">
    <div class="amazon-page-head"><div><div class="breadcrumb"><span>数据中心</span><i>/</i><strong>Amazon 数据</strong></div><h1>Amazon-数据看板</h1><p>按系列和产品查看销售、流量及广告核心指标。</p></div><span class="period-badge">{{ startDate }} 至 {{ endDate }}</span></div>
    <section class="amazon-data-module" aria-label="产品经营数据模块">
    <section class="amazon-filter-bar">
      <div class="amazon-filter-group amazon-filter-primary" aria-label="数据筛选">
        <label><span>汇总周期</span><el-select v-model="comparison" @change="handleComparisonChange"><el-option label="日" value="日"/><el-option label="周" value="周"/><el-option label="月" value="月"/><el-option label="自定义" value="自定义"/></el-select></label>
        <label><span>快速选择</span><el-select v-model="quickDatePreset" placeholder="请选择" @change="selectQuickDate"><el-option v-for="item in quickDateOptions" :key="item.key" :label="item.label" :value="item.key"/></el-select></label>
        <label><span>开始日期</span><el-date-picker v-model="startDate" type="date" value-format="YYYY-MM-DD" format="YYYY/MM/DD" :clearable="false" :disabled-date="(date) => dateDisabled(date, 'start')" @change="handleDateChange"/></label>
        <label><span>结束日期</span><el-date-picker v-model="endDate" type="date" value-format="YYYY-MM-DD" format="YYYY/MM/DD" :clearable="false" :disabled-date="(date) => dateDisabled(date, 'end')" @change="handleDateChange"/></label>
        <label><span>站点</span><el-select v-model="site" multiple collapse-tags collapse-tags-tooltip @change="handleSiteChange"><el-option v-for="item in sites" :key="item" :label="item" :value="item"><template #default><span class="amazon-filter-option-label">{{ item }}</span><button type="button" class="amazon-only-filter-button" @mousedown.stop.prevent @click.stop.prevent="selectOnlySite(item)">仅筛选此项</button></template></el-option></el-select></label>
        <label><span>币种</span><el-select v-model="currency" @change="handleCurrencyChange"><el-option v-for="item in currencyOptions" :key="item.value" :label="item.label" :value="item.value"/></el-select></label>
        <label><span>系列</span><el-select v-model="selectedSeries" multiple collapse-tags collapse-tags-tooltip placeholder="全部系列" @change="load"><el-option v-for="item in seriesOptions" :key="item" :label="displaySeries(item)" :value="item"><template #default><span class="amazon-filter-option-label">{{ displaySeries(item) }}</span><button type="button" class="amazon-only-filter-button" @mousedown.stop.prevent @click.stop.prevent="selectOnlySeries(item)">仅筛选此项</button></template></el-option></el-select></label>
        <label><span>产品</span><el-select v-model="selectedProducts" multiple collapse-tags collapse-tags-tooltip placeholder="全部产品" @change="load"><el-option v-for="item in productOptions" :key="item" :label="displayProduct(item)" :value="item"><template #default><span class="amazon-filter-option-label">{{ displayProduct(item) }}</span><button type="button" class="amazon-only-filter-button" @mousedown.stop.prevent @click.stop.prevent="selectOnlyProduct(item)">仅筛选此项</button></template></el-option></el-select></label>
      </div>
      <div class="amazon-filter-group amazon-filter-view" aria-label="查看方式">
        <label class="amazon-summary-only-filter"><span>查看方式：</span><span class="amazon-checkbox-control"><input v-model="summaryOnly" type="checkbox" />仅查看汇总</span><span class="amazon-checkbox-control"><input v-model="modelSummaryOnly" type="checkbox" />按型号汇总</span><span class="amazon-checkbox-control"><input v-model="siteSummaryOnly" type="checkbox" />按站点汇总</span></label>
      </div>
    </section>
     <section class="amazon-table-panel"><div class="amazon-panel-head"><div><span class="section-label">产品经营数据</span><h2>系列与产品汇总</h2></div><div class="amazon-panel-actions"><small>全部系列 · 全部产品 · {{ selectedSiteLabel }} · {{ currencyLabel }} · {{ comparison }}汇总</small><label class="comparison-toggle" title="对比上一同长度区间"><input v-model="showComparison" type="checkbox" @change="load"><span>查看环比</span></label><button ref="columnConfigButton" class="column-config-button" type="button" @click="toggleColumnConfig" :aria-expanded="columnConfigOpen" aria-controls="amazon-column-config"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16M4 12h16M4 19h16"/><circle cx="8" cy="5" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="10" cy="19" r="2"/></svg><span>列配置</span></button><button class="table-refresh-button" type="button" @click="refreshData" :disabled="loading" aria-label="刷新数据" title="重新抓取数据"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8 8 0 0 0-14.9-4M4 5v5h5M4 13a8 8 0 0 0 14.9 4M20 19v-5h-5"/></svg><span>刷新</span></button><Teleport to="body"><div v-if="columnConfigOpen" id="amazon-column-config" class="column-config-panel column-config-panel-floating" role="dialog" aria-label="列配置" :style="{ top: `${columnConfigPosition.top}px`, left: `${columnConfigPosition.left}px` }"><div class="column-config-title"><strong>列配置</strong><span>可隐藏或显示数据列</span></div><div class="column-config-list"><button v-for="column in dataColumns" :key="column.key" type="button" class="column-config-item" @click="toggleColumn(column)"><span>{{ column.label }}</span><svg viewBox="0 0 24 24" :class="{ 'is-hidden': !column.visible }" aria-hidden="true"><path d="M2.5 12s3.5-6 9.5-6 9.5 6-9.5 6-9.5 6-9.5 6-9.5-6-9.5-6Z"/><circle cx="12" cy="12" r="2.5"/><path v-if="!column.visible" d="m4 4 16 16"/></svg></button></div></div></Teleport></div></div>
      <div
        v-if="!error && !loading && dataQualityNotice"
        class="amazon-data-quality-notice"
        role="status"
        aria-live="polite"
      >
        <span>数据降级提示</span>
        <p>{{ dataQualityNotice }}</p>
      </div>
      <DashboardState v-if="error" state="error" title="系列与产品汇总加载失败" :message="error" />
        <DashboardState v-else-if="loading" state="loading" title="正在从领星同步数据" message="正在读取产品表现、广告指标和环比数据，请稍候。" />
        <div v-else class="amazon-table-wrap" :style="tableHeight ? { height: `${tableHeight}px`, maxHeight: `${tableHeight}px` } : undefined"><table class="amazon-table" :class="{ 'comparison-enabled': showComparison }" :style="tableStyle"><thead><tr><th v-for="column in fixedColumns" :key="column.key" :class="`${column.key}-header`" :style="columnStyle(column)"><span>{{ column.label }}</span><i class="column-resize-handle" role="separator" aria-orientation="vertical" title="拖动调整列宽" @pointerdown="startResize($event, column)"></i></th><th v-for="column in visibleDataColumns" :key="column.key" :style="columnStyle(column)" @dragover.prevent @drop="dropColumn($event, column)"><span draggable="true" :class="{ 'column-dragging': draggedColumnKey === column.key }" @dragstart="startColumnDrag($event, column)" @dragend="endColumnDrag">{{ column.label }}</span><button type="button" class="column-sort-button" :class="{ 'is-desc': sortState.key === column.key && sortState.direction === 'desc', 'is-asc': sortState.key === column.key && sortState.direction === 'asc' }" :aria-label="`${column.label}排序：${sortState.key === column.key ? (sortState.direction === 'desc' ? '降序' : '升序') : '初始状态'}`" @click.stop="cycleSort(column)"><i aria-hidden="true"></i></button><i class="column-resize-handle" role="separator" aria-orientation="vertical" :title="`拖动调整${column.label}列宽`" @pointerdown="startResize($event, column)"></i></th></tr></thead><tbody><tr v-for="row in displayRows" :key="row.key" :class="row.type"><td class="period-cell" :class="{ 'period-blank': !row.periodFirst }" :style="columnStyle(fixedColumns[0])" :title="row.periodFirst ? row.period : ''">{{ row.periodFirst ? row.period : '' }}</td><td class="site-cell" :style="columnStyle(fixedColumns[1])">{{ row.type === 'period-total' || row.type === 'range-total' ? '' : (row.site || (site.length === 1 ? site[0] : '—')) }}</td><td class="series-cell" :style="columnStyle(fixedColumns[2])"><span class="series-content"><button v-if="row.type === 'group'" class="amazon-toggle" @click="toggle(row)" :aria-label="`${row.expanded ? '收起' : '展开'}${displaySeries(row.series)}`">{{ row.expanded ? '−' : '+' }}</button><span v-else-if="row.type === 'detail'" class="tree-branch">└</span><button v-if="row.type === 'detail'" type="button" :class="['product-name-button', { copied: copiedProductKey === row.key }]" @mouseenter="showProductTooltip(row, $event)" @mouseleave="hideProductTooltip" @focus="showProductTooltip(row, $event)" @blur="hideProductTooltip" @click.stop="copyProductLink(row)">{{ displayProduct(row.product) }}</button><span v-else>{{ displaySeries(row.series) }}</span></span></td><td v-for="column in visibleDataColumns" :key="column.key" :style="columnStyle(column)"><div class="metric-cell-stack"><span v-if="adBreakdownMetricKeys.has(column.key)" class="metric-with-breakdown"><span>{{ cellValue(row.metrics, column) }}</span><span class="ad-breakdown-control" :class="{ open: breakdownOpenKey === breakdownKey(row, column) }" @mouseenter="keepBreakdownOpen" @mouseleave="scheduleCloseBreakdown"><button type="button" class="ad-breakdown-button" :aria-label="`${column.label}的SP、SB、SBV、SD明细`" @click.stop="toggleBreakdown(row, column, $event)"><i aria-hidden="true"></i></button></span></span><template v-else>{{ cellValue(row.metrics, column) }}</template><span v-if="showComparison" :class="['period-comparison-delta', periodComparison(row, column)?.status]">{{ periodComparison(row, column)?.text }}</span></div></td></tr><tr v-if="!displayRows.length"><td :colspan="fixedColumns.length + visibleDataColumns.length" class="amazon-empty">当前筛选范围暂无匹配数据</td></tr></tbody></table></div><i class="table-height-resize-handle" role="separator" aria-orientation="horizontal" title="拖动调整表格高度" @pointerdown="startTableResize"></i>
      <Teleport to="body"><div v-if="productTooltip" class="product-asin-tooltip-floating" role="tooltip" :style="{ top: `${productTooltip.top}px`, left: `${productTooltip.left}px` }">ASIN：{{ productTooltip.asin || "暂无" }}</div></Teleport>
      <Teleport to="body"><div v-if="breakdownOpenKey && breakdownRow && breakdownColumn" class="ad-breakdown-popover ad-breakdown-popover-floating" role="tooltip" :style="{ top: `${breakdownPosition.top}px`, left: `${breakdownPosition.left}px` }" @mouseenter="keepBreakdownOpen" @mouseleave="scheduleCloseBreakdown"><strong>{{ breakdownColumn.label }}明细</strong><span v-for="adType in adBreakdownTypes" :key="adType.key"><b>{{ adType.label }}</b><em>{{ breakdownValue(breakdownRow.metrics, breakdownColumn.key, adType.key) }}</em></span><small v-if="!breakdownHasData(breakdownRow.metrics)">暂无四类广告明细</small></div></Teleport>
    </section>
    </section>
    <AmazonStrategyBoard :api-base="apiBase" />
    <AmazonAdsCharts :api-base="apiBase" />
    <AmazonPlanBoard :api-base="apiBase" plan-type="ad" />
     <div v-if="copyMessage" class="amazon-copy-toast" role="status" aria-live="polite">{{ copyMessage }}</div>
   </div>
 </template>
