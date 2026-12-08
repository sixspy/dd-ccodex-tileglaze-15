const BoothsView = {
  props: ["api"],
  data() { return { items: [], err: "" }; },
  async mounted() {
    try {
      const r = await this.api("/api/mes/booths");
      this.items = r.items || [];
    } catch (e) { this.err = String(e.message || e); }
  },
  template: `
  <section class="mes-table-wrap">
    <table class="mes-data">
      <thead><tr><th>喷釉位</th><th>喷枪对中</th><th>枪下占用</th><th>未扫车占枪？</th></tr></thead>
      <tbody>
        <tr v-for="b in items" :key="b.booth_code">
          <td>{{ b.booth_code }}</td>
          <td>{{ b.gun_centered ? "是" : "否" }}</td>
          <td>{{ b.holder || "空闲" }}</td>
          <td :style="{color: b.holder ? 'var(--danger)' : 'var(--fg-dim)'}">
            {{ b.holder ? "有车在枪下" : "无" }}
          </td>
        </tr>
      </tbody>
    </table>
    <p class="err" v-if="err">{{ err }}</p>
  </section>
  `,
};
