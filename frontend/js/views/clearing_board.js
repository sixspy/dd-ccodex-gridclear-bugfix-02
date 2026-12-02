export const clearingBoardView = `
<section class="view clearing-board" v-if="tab===0">
  <header class="view-head"><h2>出清看板</h2><p class="muted">边际电价、叠供阶梯与演算痕迹</p></header>
  <div class="toolbar">
    <select v-model.number="selectedPeriod" @change="loadPeriodBoard">
      <option v-for="p in periods" :key="p.id" :value="p.id">{{ p.trade_date }} {{ p.period_code }}</option>
    </select>
    <button class="btn accent" v-if="canDispatch" @click="doCloseGate">关申报闸</button>
    <button class="btn" v-if="canDispatch" @click="doFormalRun">正式出清</button>
    <button class="btn ghost" v-if="canDispatch" @click="doTrialRun">试算出清</button>
    <button class="btn" v-if="canDispatch" @click="doSealLatest">封存最近快照</button>
  </div>
  <div class="kpi-grid" v-if="board">
    <motion-card v-for="k in boardKpis" :key="k.label" :label="k.label" :value="k.value"/>
  </div>
  <div class="cert-board-panel" v-if="board && board.cert_gate">
    <h3>证书闸联查 <span class="muted">证书有效期栏 × 申报闸放行记录（gridclear-bugfix-02）</span></h3>
    <div class="kpi-grid">
      <motion-card label="有效证书主体" :value="board.cert_gate.valid_subject_count"/>
      <motion-card label="过期证书主体" :value="board.cert_gate.expired_subject_count"/>
      <motion-card label="本时段正式放行行" :value="board.cert_gate.formal_release_count"/>
      <motion-card label="影子拒放待结" :value="board.cert_gate.pending_shadow_count"/>
    </div>
    <ul class="cert-expired-list" v-if="board.cert_gate.expired_subjects.length">
      <li v-for="s in board.cert_gate.expired_subjects" :key="s.participant_key" class="cert-expired-item">
        <span class="pill cert-expired">证书过期</span>
        <strong>{{ s.participant_name }}</strong>
        <code>{{ s.participant_key }}</code>
        <span class="muted">有效期至 {{ s.cert_valid_to }}</span>
        <span class="cert-board-hint">该主体曲线禁过申报闸，请到「申报闸」页联查处置</span>
      </li>
    </ul>
  </div>
  <svg class="merit-svg" viewBox="0 0 480 200" v-if="meritPolyline">
    <polyline :points="meritPolyline" fill="none" stroke="#48f2b5" stroke-width="2"/>
  </svg>
  <table class="data-table"><thead><tr><th>时间</th><th>模式</th><th>边际价</th><th>出清量</th></tr></thead>
    <tbody><tr v-for="r in clearingRuns" :key="r.id"><td>{{r.created_at}}</td><td>{{r.run_mode}}</td><td class="num">{{r.marginal_price}}</td><td class="num">{{r.total_cleared_mwh}}</td></tr></tbody>
  </table>
</section>`;