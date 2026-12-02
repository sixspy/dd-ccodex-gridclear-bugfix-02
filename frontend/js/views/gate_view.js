// gridclear-bugfix-02 · 申报闸页：证书有效期栏与放行记录联查（非角标补丁）。
// 数据来自 GET /api/gates/overview（时段 × 主体）与 GET /api/gates/shadow（乙写法影子拒放表）。
export const gateView = `
<section class="view gate-view" v-if="tab===1">
  <header class="view-head">
    <h2>申报闸 · 证书有效期联查</h2>
    <p class="muted">盯证书有效期与放行记录：过期证书主体禁过申报闸；甲写法同事务硬拒，乙写法影子拒放留痕</p>
  </header>

  <div class="gate-legend">
    <span class="pill cert-ok">证书有效 · 可报</span>
    <span class="pill cert-expired">证书过期/未登记 · 禁报</span>
    <span class="pill report-no">假通清零</span>
    <code class="mutex-key-tag">互斥键段：gc_b02:过期放行互斥:period:&lt;时段&gt;:subject:&lt;主体&gt;</code>
  </div>

  <div class="toolbar">
    <button class="btn ghost" @click="reloadGatePage()">刷新联查</button>
    <span class="muted">联查行 {{ gateOverview.length }} 条（时段 × 主体）</span>
  </div>

  <div class="table-scroll">
  <table class="data-table gate-joint-table">
    <thead>
      <tr>
        <th>交易日 / 时段</th>
        <th>申报闸</th>
        <th>市场主体</th>
        <th>证书编号</th>
        <th>证书有效期栏</th>
        <th>证书状态</th>
        <th>闸页可报</th>
        <th>正式放行行</th>
        <th>最近放行</th>
        <th>影子待结</th>
        <th>闸口操作</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="r in gateOverview" :key="r.period_id + '-' + r.participant_key"
          :class="{ 'row-cert-expired': !r.cert_valid }">
        <td>
          {{ r.trade_date }} {{ r.period_code }}
          <br /><small class="muted">{{ r.hour_start }}-{{ r.hour_end }}</small>
        </td>
        <td>
          <span class="pill" :class="r.gate_state === 'closed' ? 'gate-closed' : 'gate-open'">
            {{ r.gate_state === 'closed' ? '已关闸' : '开放中' }}
          </span>
        </td>
        <td>
          <strong>{{ r.participant_name }}</strong>
          <br /><code>{{ r.participant_key }}</code>
        </td>
        <td><code>{{ r.cert_no || '未登记' }}</code></td>
        <td :class="{ 'cert-date-expired': r.cert_expired }">
          {{ r.cert_valid_from || '—' }} ~ {{ r.cert_valid_to || '—' }}
          <br />
          <small class="muted" v-if="r.cert_days_left !== null && r.cert_days_left >= 0">剩余 {{ r.cert_days_left }} 天</small>
          <small class="cert-date-expired" v-else-if="r.cert_expired">已过期 {{ -r.cert_days_left }} 天</small>
        </td>
        <td>
          <span class="pill" :class="r.cert_valid ? 'cert-ok' : 'cert-expired'">
            {{ r.cert_valid ? '有效' : (r.cert_reason === 'cert_missing' ? '未登记证书' : '证书过期') }}
          </span>
        </td>
        <td>
          <span class="pill" :class="r.reportable ? 'report-yes' : 'report-no'">
            {{ r.reportable ? '可报' : '禁报' }}
          </span>
          <div v-if="!r.reportable" class="block-reason">{{ r.report_block_reason }}</div>
        </td>
        <td class="num"><strong>{{ r.formal_release_count }}</strong></td>
        <td><small>{{ r.latest_release_at || '—' }}</small></td>
        <td>
          <span v-if="r.pending_shadow_count" class="pill shadow-pending">{{ r.pending_shadow_count }}</span>
          <span v-else class="muted">—</span>
        </td>
        <td class="gate-actions">
          <button class="btn sm accent"
                  v-if="canDispatch"
                  :disabled="!r.reportable"
                  :title="r.reportable ? '证书核验与正式放行记录同一事务' : r.report_block_reason"
                  @click="doCertRelease(r)">
            核验放行
          </button>
          <button class="btn sm"
                  v-if="canTrade && !r.cert_valid"
                  title="乙写法：过期放行意图进影子拒放表"
                  @click="doCertIntent(r)">
            送影子拒放
          </button>
          <span v-if="!canDispatch && !canTrade" class="muted">只读</span>
        </td>
      </tr>
    </tbody>
  </table>
  </div>

  <h3 class="section-title">影子拒放表（写法乙 · 过期放行意图，补证后原子记拒放审计）</h3>
  <div class="table-scroll">
  <table class="data-table">
    <thead>
      <tr>
        <th>#</th><th>登记时间</th><th>时段</th><th>主体</th><th>机组</th>
        <th>拒放原因</th><th>影子状态</th><th>登记人</th><th>补证结案时间</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="s in shadowRows" :key="s.id">
        <td>{{ s.id }}</td>
        <td><small>{{ s.created_at }}</small></td>
        <td>{{ s.trade_date || '—' }} {{ s.period_code || '' }}</td>
        <td>{{ s.participant_name || s.participant_key }}<br /><code>{{ s.participant_key }}</code></td>
        <td>{{ s.unit_code || '—' }}</td>
        <td><span class="pill cert-expired">{{ s.reason }}</span></td>
        <td>
          <span class="pill" :class="s.shadow_status === 'pending' ? 'shadow-pending' : 'cert-ok'">
            {{ s.shadow_status === 'pending' ? '待补证结案' : '已原子记拒放审计' }}
          </span>
        </td>
        <td>{{ s.actor }}</td>
        <td><small>{{ s.resolved_at || '—' }}</small></td>
      </tr>
      <tr v-if="!shadowRows.length">
        <td colspan="9" class="muted">暂无过期放行意图影子记录</td>
      </tr>
    </tbody>
  </table>
  </div>
</section>`;
