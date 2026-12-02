export const participantsView = `
<section class="view participants" v-if="tab===8">
  <header class="view-head">
    <h2>市场主体</h2>
    <p class="muted">发电、购电与在册状态；交易证书有效期栏与申报闸联查（gridclear-bugfix-02）</p>
  </header>
  <table class="data-table">
    <thead>
      <tr>
        <th>编码</th><th>名称</th><th>类别</th><th>状态</th>
        <th>证书编号</th><th>证书有效期栏</th><th>证书状态</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="p in participantRows" :key="p.id" :class="{ 'row-cert-expired': p.cert_expired }">
        <td>{{ p.participant_key }}</td>
        <td>{{ p.participant_name }}</td>
        <td><span class="pill cat">{{ p.category }}</span></td>
        <td>{{ p.status }}</td>
        <td><code>{{ p.cert_no || '未登记' }}</code></td>
        <td :class="{ 'cert-date-expired': p.cert_expired }">
          {{ p.cert_valid_from || '—' }} ~ {{ p.cert_valid_to || '—' }}
        </td>
        <td>
          <span class="pill" :class="p.cert_valid ? 'cert-ok' : 'cert-expired'">
            <template v-if="p.cert_valid">有效（剩 {{ p.cert_days_left }} 天）</template>
            <template v-else-if="p.cert_reason === 'cert_missing'">未登记证书</template>
            <template v-else>证书已过期 · 禁过申报闸</template>
          </span>
        </td>
      </tr>
    </tbody>
  </table>

  <form v-if="canDispatch" class="cert-renew-form" @submit.prevent="doRenewCert">
    <h4>补证 / 续期（出清调度）</h4>
    <p class="muted">补证提交后，服务端在同一事务内把该主体待结的影子拒放意图原子结案并记「证书过期拒放」审计。</p>
    <div class="cert-renew-grid">
      <select v-model="renewForm.participant_key" required>
        <option value="" disabled>选择主体</option>
        <option v-for="p in participantRows" :key="p.participant_key" :value="p.participant_key">
          {{ p.participant_name }}（{{ p.participant_key }}）
        </option>
      </select>
      <input v-model="renewForm.cert_no" placeholder="新证书编号，如 CERT-GE-2026-RENEW" required/>
      <label class="date-field">起
        <input type="date" v-model="renewForm.valid_from" required/>
      </label>
      <label class="date-field">止
        <input type="date" v-model="renewForm.valid_to" required/>
      </label>
      <button class="btn accent">补证并原子记拒放审计</button>
    </div>
  </form>
</section>`;
