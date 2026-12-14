<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { createResource } from 'frappe-ui'
import PageHeader from '@/components/PageHeader.vue'
import AsyncState from '@/components/AsyncState.vue'
import TabBar from '@/components/TabBar.vue'
import ReportCatalog from '@/components/reports/ReportCatalog.vue'
import ReportFilters from '@/components/reports/ReportFilters.vue'
import ReportTable from '@/components/reports/ReportTable.vue'
import ExportMenu from '@/components/reports/ExportMenu.vue'
import ExportLog from '@/components/reports/ExportLog.vue'
import SavedViews from '@/components/reports/SavedViews.vue'
import { session } from '@/lib/session'
import { call } from '@/lib/api'
import { presetRange } from '@/lib/datePresets'
import { today } from '@/lib/dates'
import { ALL_COMPANIES, fromQuery, toQuery } from '@/lib/reportQuery'
import { roundHours } from '@/lib/hours'
import { sortMessage } from '@/lib/sortAria'
import { readRecentReports, recordRecentReport } from '@/lib/recentReports'
import { toPlainError } from '@/lib/errorMap'

// Plan 2026-10-04-001 U4. Two routes, one page:
//   /reports              the catalog: what `get_report_catalog` says this
//                         caller may run, in families, searchable
//   /reports/<key>        one report: filter bar, Run, the shaped table
//
// The page never decides access. The catalog is the server's answer, and
// `run_report` / `search_report_options` re-check it per call. A key that is
// not in this caller's catalog (an HR Manager's link opened by an HR User)
// gets the same refusal the server would give.
//
// Run is explicit (resolved decision 14). A link carrying report state --
// a shared URL, People.vue's `?employee=` -- runs on open; edits after a run
// mark the results stale until Run is pressed again. Sorting is server-side
// (resolved decision 7) so changing it re-runs; hidden columns are URL state
// only.
const props = defineProps({
  reportKey: { type: String, default: '' },
})

const route = useRoute()
const router = useRouter()

const catalogResource = createResource({ url: 'helixhr.api.get_report_catalog', auto: true })
const catalog = computed(() => catalogResource.data || [])
const entry = computed(() => catalog.value.find((item) => item.key === props.reportKey) || null)
const refused = computed(() => !!props.reportKey && !!catalogResource.data && !entry.value)

// Carried from People.vue onto whichever report is opened from the catalog.
const carryQuery = computed(() =>
  typeof route.query.employee === 'string' ? { employee: route.query.employee } : {},
)

// --- report state -----------------------------------------------------------

const filters = ref({})
const groupBy = ref([])
const sort = ref(null)
// null until the viewer picks columns: then `shownHidden` is the result's
// default-hidden ID columns (each sits beside its name column).
const hidden = ref(null)
const lastRun = ref(null)

const reportResource = createResource({ url: 'helixhr.api.run_report', method: 'POST', auto: false })
const result = computed(() => (lastRun.value ? reportResource.data : null))
const shownHidden = computed(() => {
  if (hidden.value) return hidden.value
  const columns = result.value?.columns
  return columns ? columns.filter((column) => column.default_hidden).map((column) => column.fieldname) : null
})

function defaults(item) {
  const values = {}
  for (const spec of item.filters) {
    if (spec.default !== null && spec.default !== undefined && spec.default !== '') values[spec.name] = spec.default
  }
  // Plan 2026-10-14-001 U10: a caller offered several companies starts on
  // the default one; a single-company caller sends none, exactly as before.
  // Plan 2026-10-15-001 R2: the server's default is "All my companies" only
  // when it can be exported in full.
  if (item.companies?.length > 1 || item.combined_option) values.company = item.company || item.companies?.[0]?.company
  const range = item.default_preset ? presetRange(item.default_preset, today()) : null
  return range ? { ...values, ...range } : values
}

function snapshot() {
  return JSON.stringify({ filters: filters.value, groupBy: groupBy.value })
}

const stale = computed(() => !!lastRun.value && lastRun.value !== snapshot())

function syncUrl() {
  router.replace({
    name: 'ReportView',
    params: { reportKey: entry.value.key },
    query: toQuery(
      { filters: filters.value, groupBy: groupBy.value, sort: sort.value, hidden: hidden.value },
      entry.value,
    ),
  })
}

function cleanFilters() {
  return Object.fromEntries(
    Object.entries(filters.value).filter(([, value]) => value !== '' && value !== null && value !== undefined),
  )
}

// U11 (HR-16, KTD13): the catalog's "Recently run" strip. Keys only, read
// back through the catalog so a report no longer granted drops out; null
// (storage unavailable) hides the strip.
const recentKeys = ref(readRecentReports(session.user))
const recentEntries = computed(() =>
  (recentKeys.value || []).map((key) => catalog.value.find((item) => item.key === key)).filter(Boolean),
)

function run() {
  if (!entry.value) return
  syncUrl()
  lastRun.value = snapshot()
  recentKeys.value = recordRecentReport(session.user, entry.value.key)
  reportResource.submit({
    report_key: entry.value.key,
    filters: cleanFilters(),
    group_by: groupBy.value,
    sort: sort.value,
  })
}

// Plan 2026-10-14-001 U10: export rights and the Desk hand-off follow the
// picked company. The Desk link is offered for the default company only.
// Plan 2026-10-15-001 R1/R5: combined run offers "All my companies" option
// and may block export if not every company allows it.
const pickedCompany = computed(() =>
  entry.value?.companies?.find((option) => option.company === filters.value.company) || null,
)
const isCombined = computed(() => filters.value.company === ALL_COMPANIES)
const canExport = computed(() => {
  if (isCombined.value) return !!entry.value?.combined_exportable
  return pickedCompany.value ? !!pickedCompany.value.can_export : !!entry.value?.can_export
})
// R5: the visible reason names the company that blocks a combined export.
const exportBlockedReason = computed(() => {
  if (!isCombined.value || canExport.value) return ''
  const blocking = entry.value?.blocking_companies || []
  return `Export is off for All my companies: you can't export this report for ${blocking.join(', ')}.`
})
const canOpenInDesk = computed(
  () => !!entry.value?.can_open_in_desk && (!filters.value.company || filters.value.company === entry.value.company),
)

// U5: an export is the screen's own query (hidden columns left out).
const exportQuery = computed(() => ({
  filters: cleanFilters(),
  group_by: groupBy.value,
  sort: sort.value,
  // null (no run yet) lets the server apply the same defaults.
  hidden: shownHidden.value,
}))

// U12: saved views store the URL state; applying one runs it as the viewer.
const currentQuery = computed(() =>
  entry.value
    ? toQuery({ filters: filters.value, groupBy: groupBy.value, sort: sort.value, hidden: hidden.value }, entry.value)
    : {},
)

function applyView(query) {
  if (!entry.value) return
  const parsed = fromQuery(query, entry.value)
  filters.value = { ...defaults(entry.value), ...parsed.filters }
  groupBy.value = parsed.groupBy
  sort.value = parsed.sort
  hidden.value = parsed.hidden
  run()
}

// U5: the export log tab on the catalog page, for System Manager / Portal
// Admin -- `canAdminPortal` is the same `can_admin_portal` predicate
// `get_export_log` enforces. HR Manager is refused since plan 2026-10-06-001
// U3. A Portal Admin with no report role has an empty catalog, so the log is
// all this page shows them.
const showExportLog = computed(() => session.canAdminPortal)
const tabs = computed(() =>
  catalog.value.length
    ? [{ key: 'reports', label: 'Reports' }, { key: 'exports', label: 'Export log' }]
    : [{ key: 'exports', label: 'Export log' }],
)
// TabBar draws nothing for a single tab, so the panel is named only when a bar exists.
const hasTabBar = computed(() => showExportLog.value && tabs.value.length > 1)
const pickedTab = ref('reports')
const catalogTab = computed(() => (catalog.value.length ? pickedTab.value : 'exports'))
// AI-09: the catalog's promise is wrong for someone who can only read the log.
const exportLogOnly = computed(() => showExportLog.value && !!catalogResource.data && !catalog.value.length)
const subtitle = computed(() => {
  if (entry.value) return entry.value.question
  if (exportLogOnly.value) return 'Who exported which report, when, and with which filters.'
  return 'Named questions, answered inside the portal.'
})

// (Re)initialise when the report changes -- not on our own URL writes.
watch(
  entry,
  (item, previous) => {
    if (!item || item.key === previous?.key) return
    const parsed = fromQuery(route.query, item)
    filters.value = { ...defaults(item), ...parsed.filters }
    groupBy.value = parsed.groupBy
    sort.value = parsed.sort
    hidden.value = parsed.hidden
    lastRun.value = null
    reportResource.reset?.()
    if (parsed.hasState) run()
  },
  { immediate: true },
)

// Said from here, not from the table: the results area swaps for a skeleton
// while a re-run loads, which would take a status element in it away.
const sortStatus = ref('')

function onSort(value) {
  sort.value = value
  const column = value && result.value?.columns.find((item) => item.fieldname === value.field)
  sortStatus.value = column ? sortMessage(column.label || column.fieldname, value.order) : sortMessage('', null)
  if (lastRun.value) run()
  else syncUrl()
}

function onHidden(value) {
  hidden.value = value
  syncUrl()
}

// --- result states ----------------------------------------------------------

const dataRows = computed(() => (result.value?.rows || []).filter((row) => row._kind === 'row'))

// A ValidationError from `run_report` is a sentence for the user ("Choose
// Month.", "That report could not run…"), not an outage; a PermissionError
// is AsyncState's own refusal state.
const runMessage = computed(() => {
  const error = reportResource.error
  if (!error || /PermissionError/.test(error.exc_type || '')) return ''
  if (error.exc_type === 'ValidationError') return toPlainError(error, 'That report could not run.')
  return ''
})

// U7: the flagship's grid and pending figure ride along in `extra`.
const grid = computed(() => result.value?.extra?.grid || null)
const pendingHours = computed(() => result.value?.extra?.pending_hours || 0)
// U11: headline figures (joiners and leavers' attrition) above the table.
const summary = computed(() => result.value?.extra?.summary || [])

const narrowed = computed(() => !!entry.value?.filters.some(
  (spec) => !['date', 'month'].includes(spec.type) && spec.type !== 'toggle' && filters.value[spec.name],
))

const isEmpty = computed(
  () => !reportResource.loading && !reportResource.error && !!result.value && dataRows.value.length === 0,
)

const removedLabels = computed(() =>
  (result.value?.filters_removed || []).filter((name) => name !== 'company').map(
    (name) => entry.value?.filters.find((spec) => spec.name === name)?.label || name,
  ),
)
// R14: a company the caller may not use falls back to the default company
// rather than emptying the run, so it gets its own sentence.
const companyRemoved = computed(() => (result.value?.filters_removed || []).includes('company'))

// --- the secondary Desk link (System User with admin scope only) ------------
const openError = ref('')
const opening = ref(false)

async function openInDesk() {
  if (!canOpenInDesk.value) return
  openError.value = ''
  opening.value = true
  try {
    const url = await call('helixhr.api.get_report_link', {
      report: entry.value.report,
      employee: filters.value.employee || undefined,
    })
    window.open(url, '_blank', 'noopener')
  } catch (error) {
    openError.value = toPlainError(error, "That report didn't open. Try again.")
  } finally {
    opening.value = false
  }
}
</script>

<template>
  <div>
    <PageHeader
      title="Reports"
      :subtitle="subtitle"
    />

    <AsyncState
      :resource="catalogResource"
      section="report-catalog"
      :empty="false"
      skeleton="card"
      :skeleton-rows="4"
    >
      <!-- Zero granted: the same words as every other refusal. -->
      <div
        v-if="(!catalog.length && !(showExportLog && !reportKey)) || refused"
        class="surface-card p-5 text-sm text-ink-gray-6"
        role="alert"
      >
        <p class="font-medium text-ink-gray-9">
          You don't have access to this
        </p>
        <p class="mt-1">
          <template v-if="refused">
            That report is not offered to you here.
          </template>
          If you think that's wrong, ask HR to check your access.
        </p>
        <router-link
          v-if="refused && catalog.length"
          :to="{ name: 'Reports' }"
          class="mt-3 inline-flex min-h-11 items-center text-blue-700 underline underline-offset-2"
        >
          &larr; All reports
        </router-link>
      </div>

      <template v-else-if="!entry">
        <!-- Two views of this page, not routes, so a tablist. A Portal Admin
             with no report role has the export log alone: one tab is no
             choice, so no bar (AI-09). -->
        <TabBar
          v-if="showExportLog"
          v-model="pickedTab"
          class="mb-4"
          :tabs="tabs"
          label="Reports sections"
          panel-id="reports-sections"
        />
        <div
          :role="hasTabBar ? 'tabpanel' : undefined"
          :aria-labelledby="hasTabBar ? `reports-sections-tab-${catalogTab}` : undefined"
        >
          <ExportLog v-if="showExportLog && catalogTab === 'exports'" />
          <ReportCatalog
            v-else
            :catalog="catalog"
            :recent="recentEntries"
            :carry-query="carryQuery"
          />
        </div>
      </template>

      <template v-else>
        <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
          <router-link
            :to="{ name: 'Reports' }"
            class="-my-2 inline-flex min-h-11 items-center text-sm text-blue-700 underline underline-offset-2"
          >
            &larr; All reports
          </router-link>

          <div
            class="flex flex-wrap items-center gap-3"
            data-slot="report-actions"
          >
            <SavedViews
              :report-key="entry.key"
              :current-query="currentQuery"
              @apply="applyView"
            />
            <ExportMenu
              :report-key="entry.key"
              :can-export="canExport"
              :disabled-reason="exportBlockedReason"
              :query="exportQuery"
            />
            <button
              v-if="canOpenInDesk"
              type="button"
              class="-my-2 inline-flex min-h-11 cursor-pointer items-center text-sm text-blue-700 underline underline-offset-2"
              :disabled="opening"
              @click="openInDesk"
            >
              {{ opening ? 'Opening…' : 'Open in Frappe' }}
            </button>
          </div>
        </div>

        <p
          v-if="openError"
          class="surface-alert mb-4 p-3 text-sm"
          role="alert"
        >
          {{ openError }}
        </p>

        <h2 class="type-section mb-3 font-heading text-ink-gray-9">
          {{ entry.label }}
        </h2>

        <ReportFilters
          v-model="filters"
          v-model:group-by="groupBy"
          :entry="entry"
          :running="reportResource.loading"
          @run="run"
        />

        <p
          v-if="!lastRun"
          class="surface-inset p-4 text-sm text-ink-gray-7"
        >
          Choose filters, then press Run report.
        </p>

        <template v-else>
          <p
            v-if="stale && !reportResource.loading"
            class="surface-inset mb-3 p-3 text-sm text-ink-gray-7"
            role="status"
          >
            Filters changed. These results are out of date until you run the report again.
          </p>
          <p
            v-if="removedLabels.length"
            class="surface-inset mb-3 p-3 text-sm text-ink-gray-7"
            role="status"
          >
            {{ removedLabels.join(', ') }}: outside what you can report on, so nothing is shown.
          </p>
          <p
            v-if="companyRemoved"
            class="surface-inset mb-3 p-3 text-sm text-ink-gray-7"
            role="status"
          >
            Company: outside what you can report on, so this shows {{ result.filters?.company || 'your own company' }} instead.
          </p>
          <p
            v-if="runMessage"
            class="surface-alert mb-3 p-3 text-sm"
            role="alert"
          >
            {{ runMessage }}
          </p>

          <!-- Plan 2026-10-05-001 U8: the flagship names its project and customer. -->
          <p
            v-if="grid && result?.extra?.project_name"
            class="mb-3 text-sm text-ink-gray-7"
            data-testid="project-header"
          >
            <span class="font-medium text-ink-gray-9">{{ result.extra.project_name }}</span>
            <template v-if="result.extra.customer">
              · {{ result.extra.customer }}
            </template>
          </p>

          <!-- U7: approved hours only; say what was left out (resolved decision 6). -->
          <p
            v-if="pendingHours > 0 && !reportResource.loading"
            class="surface-inset mb-3 p-3 text-sm text-ink-gray-7"
            role="note"
            data-testid="pending-hours-note"
          >
            {{ roundHours(pendingHours) }} h awaiting approval are not included.
          </p>

          <dl
            v-if="summary.length && !reportResource.loading"
            class="mb-3 flex flex-wrap gap-x-6 gap-y-2"
            data-testid="report-summary"
          >
            <div
              v-for="item in summary"
              :key="item.label"
            >
              <dt class="text-xs text-ink-gray-6">
                {{ item.label }}
              </dt>
              <dd class="text-base font-semibold tabular-nums text-ink-gray-9">
                {{ item.value }}
              </dd>
            </div>
          </dl>

          <p
            class="sr-only"
            role="status"
          >
            {{ sortStatus }}
          </p>

          <AsyncState
            v-if="!runMessage"
            :resource="reportResource"
            section="report-results"
            :empty="isEmpty"
            :empty-title="grid ? 'No approved hours in this period' : narrowed ? 'Nothing matched these filters' : 'No data in this period'"
            :empty-body="grid ? 'Try another month or project.' : narrowed ? 'Clear or change a filter, then run again.' : 'Try a wider date range.'"
            skeleton="block"
            skeleton-height="h-48"
          >
            <ReportTable
              v-if="result"
              :caption="entry.label"
              :columns="result.columns"
              :rows="result.rows"
              :total-rows="result.total_rows"
              :truncated="result.truncated"
              :company-counts="result.company_counts"
              :can-export="result.can_export"
              :sort="sort"
              :hidden="shownHidden || []"
              :grid="grid"
              :class="stale ? 'opacity-60' : ''"
              @update:sort="onSort"
              @update:hidden="onHidden"
            />
          </AsyncState>
        </template>
      </template>
    </AsyncState>
  </div>
</template>
