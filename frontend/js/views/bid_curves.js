export const bidCurvesView = `
<section class="view bid-curves" v-if="tab===2">
  <header class="view-head"><h2>申报曲线</h2><p class="muted">机组分段报价与量价叠加</p></header>
  <select v-model.number="selectedPeriod" @change="loadBids"><option v-for="p in periods" :key="p.id" :value="p.id">{{p.period_code}}</option></select>
  <div class="bid-grid">
    <article v-for="g in bidGroups" :key="g.unit" class="bid-card" :class="{ 'bid-card-cert-expired': !g.cert_valid }">
      <h3>
        {{ g.unit }} <span class="fuel">{{ g.fuel }}</span>
        <span class="pill" :class="g.cert_valid ? 'cert-ok' : 'cert-expired'">
          {{ g.cert_valid ? '主体证书有效至 ' + g.cert_valid_to : '归属主体证书过期（' + g.cert_valid_to + '）· 曲线禁报' }}
        </span>
      </h3>
      <p v-if="g.owner_name" class="muted cert-owner">归属主体：{{ g.owner_name }}（{{ g.owner_key }}）</p>
      <p v-if="!g.cert_valid" class="cert-warn">该机组归属主体证书不在有效期内，提交报价段将被申报闸以 409 拒放且不落脏行。</p>
      <ul class="seg-list">
        <li v-for="s in g.segments" :key="s.segment_no">
          <span class="seg-no">段{{ s.segment_no }}</span>
          <span class="price">{{ s.price_yuan_mwh }} 元/MWh</span>
          <span class="qty">{{ s.quantity_mwh }} MWh</span>
        </li>
      </ul>
      <div class="mini-bar">
        <div v-for="s in g.segments" :key="'b'+s.segment_no" class="bar-fill" :style="{width: barWidth(s.quantity_mwh)+'%'}"></div>
      </div>
    </article>
  </div>
  <form v-if="canTrade" class="bid-form" @submit.prevent="submitBid">
    <h4>追加报价段</h4>
    <input v-model="bidForm.unit_code" placeholder="机组编码"/>
    <input v-model.number="bidForm.segment_no" type="number" min="1"/>
    <input v-model.number="bidForm.price_yuan_mwh" type="number" step="0.01"/>
    <input v-model.number="bidForm.quantity_mwh" type="number" step="0.01"/>
    <button class="btn">提交</button>
  </form>
</section>`;