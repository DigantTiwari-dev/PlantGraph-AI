import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Plus,
  Radio,
  RefreshCw,
  Upload,
  X,
} from 'lucide-react'
import {
  acknowledgeTelemetryAlert,
  createTelemetryConnector,
  createTelemetryRule,
  fetchEquipment,
  fetchTelemetryAlerts,
  fetchTelemetryConnectors,
  fetchTelemetryRules,
  fetchTelemetrySummary,
  importTelemetryCsv,
  ingestTelemetryEvent,
} from '../services/api'

export default function TelemetryPage({ user }) {
  const [summaryData, setSummaryData] = useState({ summaries: [], events: [], stale_feeds: [] })
  const [connectors, setConnectors] = useState([])
  const [rules, setRules] = useState([])
  const [alerts, setAlerts] = useState([])
  const [equipmentList, setEquipmentList] = useState([])

  const [eqFilter, setEqFilter] = useState('')
  const [metricFilter, setMetricFilter] = useState('')
  const [sevFilter, setSevFilter] = useState('')
  const [error, setError] = useState(null)
  const [banner, setBanner] = useState(null)

  // Event & rule inputs
  const [pushForm, setPushForm] = useState({
    equipment_id: '',
    sensor_id: 'PT-101',
    metric: 'pressure',
    value: '11.5',
    unit: 'bar',
  })
  const [ruleForm, setRuleForm] = useState({
    equipment_id: '',
    metric: 'pressure',
    max_threshold: '10.0',
    min_threshold: '',
    severity: 'High',
    detection_type: 'rule_based',
  })

  const canReview = ['reviewer', 'admin'].includes(user?.workspace_role)
  const isAdmin = user?.workspace_role === 'admin'

  const loadAll = useCallback(async () => {
    try {
      const [sumRes, conRes, ruleRes, alertRes, eqRes] = await Promise.all([
        fetchTelemetrySummary({
          equipment_id: eqFilter || undefined,
          metric: metricFilter || undefined,
          limit: 40,
        }),
        fetchTelemetryConnectors(),
        fetchTelemetryRules(),
        fetchTelemetryAlerts({
          equipment_id: eqFilter || undefined,
          severity: sevFilter || undefined,
          limit: 50,
        }),
        fetchEquipment(),
      ])
      setSummaryData(sumRes)
      setConnectors(conRes)
      setRules(ruleRes)
      setAlerts(alertRes)
      setEquipmentList(eqRes)
      if (!pushForm.equipment_id && eqRes.length > 0) {
        setPushForm((p) => ({ ...p, equipment_id: eqRes[0].id }))
        setRuleForm((p) => ({ ...p, equipment_id: eqRes[0].id }))
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to load telemetry dashboard')
    }
  }, [eqFilter, metricFilter, sevFilter])

  useEffect(() => {
    loadAll()
  }, [loadAll])

  const handlePushEvent = async (e) => {
    e.preventDefault()
    setError(null)
    try {
      const res = await ingestTelemetryEvent({
        source_id: 'http-push-ui',
        sensor_id: pushForm.sensor_id,
        equipment_id: pushForm.equipment_id,
        metric: pushForm.metric,
        value: Number(pushForm.value),
        unit: pushForm.unit,
        timestamp: new Date().toISOString(),
      })
      setBanner(
        `Ingested ${res.normalized_value} ${res.normalized_unit} for ${res.equipment_id} (${res.alerts_triggered?.length || 0} alert(s) triggered).`
      )
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || 'Telemetry ingestion failed')
    }
  }

  const handleCsvUpload = async (file) => {
    if (!file) return
    setError(null)
    try {
      const res = await importTelemetryCsv(file)
      setBanner(
        `CSV import complete: ${res.ingested} ingested, ${res.duplicates} duplicates skipped, ${res.errors?.length || 0} row error(s).`
      )
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || 'CSV import failed')
    }
  }

  const handleCreateRule = async (e) => {
    e.preventDefault()
    setError(null)
    try {
      await createTelemetryRule({
        equipment_id: ruleForm.equipment_id,
        metric: ruleForm.metric,
        max_threshold: ruleForm.max_threshold ? Number(ruleForm.max_threshold) : null,
        min_threshold: ruleForm.min_threshold ? Number(ruleForm.min_threshold) : null,
        severity: ruleForm.severity,
        detection_type: ruleForm.detection_type,
      })
      setBanner(`Added ${ruleForm.detection_type} anomaly rule on ${ruleForm.equipment_id} (${ruleForm.metric}).`)
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to create threshold rule')
    }
  }

  const handleAckAlert = async (alertId, status) => {
    setError(null)
    try {
      await acknowledgeTelemetryAlert(alertId, { status })
      setBanner(`Marked alert ${alertId} as ${status}.`)
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to update alert')
    }
  }

  const handleAddSampleMqttConfig = async () => {
    setError(null)
    try {
      const c = await createTelemetryConnector({
        name: 'Plant MQTT Broker',
        connector_type: 'mqtt',
        endpoint_url: 'mqtt://broker.local:1883/plant/telemetry',
      })
      setBanner(`Connector registered with status '${c.status}'${c.last_error ? `: ${c.last_error}` : ''}`)
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || 'Connector creation failed')
    }
  }

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">
            Streaming Telemetry & Anomaly Alerts
          </h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Time-series historian streams linked to verified Relate equipment tags, unit normalization, threshold &amp; statistical anomaly alerts.
          </p>
        </div>
        <button
          type="button"
          onClick={loadAll}
          className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          <span>Refresh Telemetry</span>
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {banner && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3.5 text-xs text-emerald-200 flex items-center justify-between">
          <span>{banner}</span>
          <button type="button" onClick={() => setBanner(null)} className="cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Connected Sources */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Radio className="w-4 h-4 text-cyan-400" />
            <span>Telemetry Connectors &amp; Health ({connectors.length})</span>
          </div>
          {isAdmin && (
            <button
              type="button"
              onClick={handleAddSampleMqttConfig}
              className="text-xs px-2.5 py-1 rounded border border-slate-700 hover:bg-slate-800 text-slate-300 cursor-pointer"
            >
              + Register MQTT Adapter Check
            </button>
          )}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {connectors.map((c) => (
            <div key={c.connector_id} className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs space-y-1">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-slate-100 truncate">{c.name}</span>
                <span
                  className={`font-mono text-[10px] px-1.5 py-0.5 rounded border ${
                    c.status === 'connected' || c.status === 'ready'
                      ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                      : 'bg-amber-500/15 border-amber-500/40 text-amber-300'
                  }`}
                >
                  {c.status}
                </span>
              </div>
              <div className="font-mono text-[11px] text-slate-400">
                Type: {c.connector_type} · Last Event: {c.last_event_at || 'None yet'}
              </div>
              {c.last_error && <div className="text-[11px] text-amber-300">{c.last_error}</div>}
            </div>
          ))}
        </div>
      </div>

      {/* Push Event + Add Rule Controls */}
      {canReview && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          <form onSubmit={handlePushEvent} className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-sm text-slate-100 flex items-center gap-1.5">
                <Activity className="w-4 h-4 text-cyan-400" />
                Push Telemetry Event / Import CSV
              </span>
              <label className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded border border-slate-700 hover:bg-slate-800 text-slate-200 cursor-pointer">
                <Upload className="w-3.5 h-3.5" />
                <span>Import CSV</span>
                <input
                  type="file"
                  accept=".csv"
                  className="hidden"
                  onChange={(e) => {
                    if (e.target.files?.[0]) handleCsvUpload(e.target.files[0])
                    e.target.value = ''
                  }}
                />
              </label>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
              <select
                value={pushForm.equipment_id}
                onChange={(e) => setPushForm((p) => ({ ...p, equipment_id: e.target.value }))}
                className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
              >
                {equipmentList.map((eq) => (
                  <option key={eq.id} value={eq.id}>
                    {eq.id}
                  </option>
                ))}
              </select>
              <input
                value={pushForm.sensor_id}
                onChange={(e) => setPushForm((p) => ({ ...p, sensor_id: e.target.value }))}
                placeholder="Sensor ID"
                className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
              />
              <input
                value={pushForm.metric}
                onChange={(e) => setPushForm((p) => ({ ...p, metric: e.target.value }))}
                placeholder="Metric"
                className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
              />
              <input
                type="number"
                step="any"
                value={pushForm.value}
                onChange={(e) => setPushForm((p) => ({ ...p, value: e.target.value }))}
                className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
              />
              <input
                value={pushForm.unit}
                onChange={(e) => setPushForm((p) => ({ ...p, unit: e.target.value }))}
                placeholder="Unit"
                className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
              />
            </div>
            <button
              type="submit"
              disabled={!pushForm.equipment_id}
              className="px-3.5 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white font-semibold cursor-pointer"
            >
              Send Telemetry Reading
            </button>
          </form>

          {isAdmin && (
            <form onSubmit={handleCreateRule} className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3 text-xs">
              <div className="font-semibold text-sm text-slate-100 flex items-center gap-1.5">
                <Plus className="w-4 h-4 text-amber-400" />
                Configure Threshold / Statistical Anomaly Rule
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                <select
                  value={ruleForm.equipment_id}
                  onChange={(e) => setRuleForm((p) => ({ ...p, equipment_id: e.target.value }))}
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
                >
                  {equipmentList.map((eq) => (
                    <option key={eq.id} value={eq.id}>
                      {eq.id}
                    </option>
                  ))}
                </select>
                <input
                  value={ruleForm.metric}
                  onChange={(e) => setRuleForm((p) => ({ ...p, metric: e.target.value }))}
                  placeholder="Metric"
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
                />
                <input
                  type="number"
                  step="any"
                  value={ruleForm.max_threshold}
                  onChange={(e) => setRuleForm((p) => ({ ...p, max_threshold: e.target.value }))}
                  placeholder="Max"
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
                />
                <select
                  value={ruleForm.severity}
                  onChange={(e) => setRuleForm((p) => ({ ...p, severity: e.target.value }))}
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
                >
                  <option value="Medium">Medium</option>
                  <option value="High">High</option>
                  <option value="Critical">Critical</option>
                </select>
                <select
                  value={ruleForm.detection_type}
                  onChange={(e) => setRuleForm((p) => ({ ...p, detection_type: e.target.value }))}
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1.5 text-slate-200"
                >
                  <option value="rule_based">Rule Threshold</option>
                  <option value="statistical_zscore">Statistical Z-Score</option>
                </select>
              </div>
              <button
                type="submit"
                disabled={!ruleForm.equipment_id}
                className="px-3.5 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-semibold cursor-pointer"
              >
                Save Anomaly Rule ({rules.length} active)
              </button>
            </form>
          )}
        </div>
      )}

      {/* Filters */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 p-3 flex flex-wrap items-center gap-3 text-xs">
        <input
          value={eqFilter}
          onChange={(e) => setEqFilter(e.target.value)}
          placeholder="Filter equipment ID (e.g., P-101)..."
          className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-slate-200"
        />
        <input
          value={metricFilter}
          onChange={(e) => setMetricFilter(e.target.value)}
          placeholder="Filter metric (pressure, vibration)..."
          className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-slate-200"
        />
        <select
          value={sevFilter}
          onChange={(e) => setSevFilter(e.target.value)}
          className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-slate-200"
        >
          <option value="">All Alert Severities</option>
          <option value="Critical">Critical</option>
          <option value="High">High</option>
          <option value="Medium">Medium</option>
          <option value="Low">Low</option>
        </select>
      </div>

      {/* Streams Summary Table */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
        <div className="p-4 border-b border-slate-800 text-sm font-semibold text-slate-100">
          Linked Equipment Telemetry Streams ({summaryData.summaries?.length || 0})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#0d1424] text-[11px] uppercase tracking-wider text-slate-400 border-b border-slate-800">
              <tr>
                <th className="p-3">Equipment</th>
                <th className="p-3">Sensor / Metric</th>
                <th className="p-3">Latest Value</th>
                <th className="p-3">Historical (Min / Avg / Max)</th>
                <th className="p-3">Feed Health</th>
                <th className="p-3">Timestamp (UTC)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {(summaryData.summaries || []).length === 0 ? (
                <tr>
                  <td colSpan={6} className="p-6 text-center text-slate-500">
                    No telemetry readings ingested yet. Push an event or import CSV telemetry above.
                  </td>
                </tr>
              ) : (
                summaryData.summaries.map((s, idx) => (
                  <tr key={idx} className="hover:bg-slate-800/30">
                    <td className="p-3 font-mono font-semibold text-cyan-300">{s.equipment_id}</td>
                    <td className="p-3 text-slate-200 font-mono">
                      {s.sensor_id} · {s.metric}
                    </td>
                    <td className="p-3 font-mono font-bold text-slate-100">
                      {s.latest_value} {s.unit}
                    </td>
                    <td className="p-3 font-mono text-slate-400">
                      {s.historical_min} / {s.historical_avg} / {s.historical_max} {s.unit} ({s.sample_count})
                    </td>
                    <td className="p-3">
                      <span
                        className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                          s.feed_status === 'live'
                            ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                            : 'bg-amber-500/15 border-amber-500/40 text-amber-300'
                        }`}
                      >
                        {s.feed_status}
                      </span>
                    </td>
                    <td className="p-3 font-mono text-slate-400">{s.latest_timestamp}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Anomaly & Stale Feed Alerts */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          <AlertTriangle className="w-4 h-4 text-rose-400" />
          <span>Rule-Based &amp; Statistical Anomaly Alerts ({alerts.length})</span>
        </div>
        {alerts.length === 0 ? (
          <p className="text-xs text-slate-500">No telemetry anomaly alerts triggered.</p>
        ) : (
          <div className="space-y-2">
            {alerts.map((al) => (
              <div
                key={al.alert_id}
                className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 flex flex-wrap items-center justify-between gap-3 text-xs"
              >
                <div className="space-y-1">
                  <div className="flex items-center gap-2 font-mono">
                    <span className="font-semibold text-rose-300">{al.alert_id}</span>
                    <span className="px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/40 text-rose-200 text-[10px]">
                      {al.severity}
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 text-[10px]">
                      {al.detection_type}
                    </span>
                    <span className="text-cyan-300">{al.status}</span>
                  </div>
                  <p className="text-slate-200">{al.message}</p>
                </div>
                {canReview && al.status === 'open' && (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleAckAlert(al.alert_id, 'acknowledged')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-semibold cursor-pointer"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      <span>Acknowledge</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => handleAckAlert(al.alert_id, 'false_positive')}
                      className="px-2.5 py-1 rounded border border-slate-700 hover:bg-slate-800 text-slate-300 cursor-pointer"
                    >
                      False Positive
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
