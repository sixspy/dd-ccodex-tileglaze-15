const CarsView = {
  props: ["api"],
  data() {
    return { items: [], runId: 2, msg: "", err: "" };
  },
  methods: {
    async load() {
      this.err = "";
      try {
        const r = await this.api("/api/mes/cars");
        this.items = r.items || [];
      } catch (e) { this.err = String(e.message || e); }
    },
    async sweep(car) {
      this.err = ""; this.msg = "";
      try {
        const r = await this.api("/api/mes/cars/" + encodeURIComponent(car.car_no) + "/sweep", { method: "POST" });
        this.msg = "已摘清扫牌：" + car.car_no + "（" + r.sweep_note + "）";
        await this.load();
      } catch (e) { this.err = String(e.message || e); }
    },
    async loadNext(car) {
      this.err = ""; this.msg = "";
      try {
        const r = await this.api("/api/mes/load", {
          method: "POST",
          body: JSON.stringify({ car_no: car.car_no, run_id: Number(this.runId), lane: "A" }),
        });
        this.msg = "装车完成：" + car.car_no + " ← 批次#" + r.run_id;
        await this.load();
      } catch (e) {
        this.err = String(e.message || e) + "（砖回地面，装车行未改）";
      }
    },
  },
  async mounted() { await this.load(); },
  template: `
  <section>
    <div class="mes-filter-bar">
      <label>下一批次号<input v-model="runId" type="number" min="1" style="min-width:6rem" /></label>
      <button @click="load">刷新窑车</button>
    </div>
    <p class="err" v-if="err">{{ err }}</p>
    <p class="ok" v-if="msg">{{ msg }}</p>
    <div class="mes-table-wrap">
    <table class="mes-data">
      <thead><tr><th>窑车号</th><th>清扫牌</th><th>装车钮</th><th>装车态</th><th>窑压正常</th><th>备注</th><th>操作</th></tr></thead>
      <tbody>
        <tr v-for="c in items" :key="c.car_no">
          <td>{{ c.car_no }}</td>
          <td :style="{color: c.cleaned ? 'var(--accent)' : 'var(--danger)'}">{{ c.cleaned ? "已清扫" : "未清扫（牌还挂着）" }}</td>
          <td>
            <button class="load-btn" :class="{ grey: !c.cleaned }" :disabled="!c.cleaned" @click="loadNext(c)">
              {{ c.cleaned ? "装下一车" : "装车钮灰" }}
            </button>
          </td>
          <td>{{ c.load_status }}</td>
          <td>{{ c.pressure_ok ? "是" : "否" }}</td>
          <td>{{ c.sweep_note || "—" }}</td>
          <td><button class="sweep-btn" :disabled="!!c.cleaned" @click="sweep(c)">摘清扫牌</button></td>
        </tr>
      </tbody>
    </table>
    </div>
  </section>
  `,
};
