export const auditView = `
<section class="view audit" v-if="tab===10">
  <header class="view-head"><h2>操作审计</h2><p class="muted">关闸、证书核验/拒放、互斥败方、出清、封存与结算留痕</p></header>
  <div class="audit-filters">
    <button class="btn sm" :class="{ active: !auditAction }" @click="setAuditAction('')">全部</button>
    <button class="btn sm" :class="{ active: auditAction === '证书过期拒放' }" @click="setAuditAction('证书过期拒放')">证书过期拒放</button>
    <button class="btn sm" :class="{ active: auditAction === '证书核验放行' }" @click="setAuditAction('证书核验放行')">证书核验放行</button>
    <button class="btn sm" :class="{ active: auditAction === '过期放行互斥败方' }" @click="setAuditAction('过期放行互斥败方')">互斥败方</button>
    <button class="btn sm" @click="loadAudits()">刷新</button>
  </div>
  <ul class="audit-feed">
    <li v-for="a in auditRows" :key="a.id" :class="{ 'audit-cert-reject': a.action === '证书过期拒放' || a.action === '过期放行互斥败方' }">
      <time>{{ a.created_at }}</time>
      <strong>{{ a.actor }}</strong>
      <span class="audit-action" :data-action="a.action">{{ a.action }}</span>
      <code>{{ a.target }}</code>
    </li>
  </ul>
</section>`;