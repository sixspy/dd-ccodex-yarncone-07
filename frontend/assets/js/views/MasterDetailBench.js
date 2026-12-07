(function () {
  const STATUS_LABEL = {
    queued: "待排缸",
    dyeing: "染色中",
    dyed: "染毕",
    wound: "已络筒",
    finished: "成品",
    shipped: "已出库",
  };

  window.MasterDetailBench = {
    data() {
      return {
        lots: [],
        selectedId: null,
        detail: null,
        timeline: [],
        search: "",
        err: "",
        loading: false,
        // yc_f07 同筒架双路抢挂筒 · 筒架图
        creel: {
          creelId: "CREEL-F07",
          coneCode: "yarncone-07",
          diagram: null,
          busySide: "",
          racing: false,
          results: [],
          err: "",
        },
      };
    },
    computed: {
      filteredLots() {
        const q = this.search.trim().toLowerCase();
        if (!q) return this.lots;
        return this.lots.filter(
          (l) =>
            l.lot_code.toLowerCase().includes(q) ||
            (l.color_name && l.color_name.toLowerCase().includes(q))
        );
      },
    },
    methods: {
      statusText(s) {
        return STATUS_LABEL[s] || s;
      },
      sideText(side) {
        return side === "left" ? "左路" : "右路";
      },
      async refreshList() {
        this.loading = true;
        this.err = "";
        try {
          const res = await YarnApi.listCones();
          this.lots = res.items || [];
          if (!this.selectedId && this.lots.length) {
            await this.selectLot(this.lots[0].id);
          }
        } catch (e) {
          this.err = e.message;
        } finally {
          this.loading = false;
        }
      },
      async selectLot(id) {
        this.selectedId = id;
        try {
          const [d, t] = await Promise.all([YarnApi.getCone(id), YarnApi.getTimeline(id)]);
          this.detail = d;
          this.timeline = (t.events || []).slice().reverse();
        } catch (e) {
          this.err = e.message;
        }
      },
      moistureClass(pct) {
        return pct > 7.5 ? "badge badge-warn" : "badge";
      },
      // ---- yc_f07 筒架图 ----
      outlinesFor(side) {
        const d = this.creel.diagram;
        if (!d || !Array.isArray(d.outlines)) return [];
        return d.outlines.filter((o) => o.route_side === side);
      },
      async loadCreelDiagram() {
        const cid = (this.creel.creelId || "").trim();
        if (!cid) return;
        try {
          this.creel.diagram = await YarnApi.creelDiagram(cid);
        } catch (e) {
          this.creel.err = e.message;
        }
      },
      _pushResult(side, ok, message) {
        this.creel.results = [
          { side, ok, message },
          ...this.creel.results,
        ].slice(0, 8);
      },
      async hangRoute(side) {
        const cid = (this.creel.creelId || "").trim();
        const cone = (this.creel.coneCode || "").trim();
        if (!cid || !cone) {
          this.creel.err = "请填写筒架编号与筒管编号";
          return;
        }
        this.creel.busySide = side;
        this.creel.err = "";
        try {
          const r = await YarnApi.creelHang({
            creel_id: cid,
            cone_code: cone,
            route_side: side,
          });
          this._pushResult(
            side,
            true,
            this.sideText(side) + "抢挂胜出，" + r.cone_code + " 正式挂筒行 #" + r.hang_id +
              (r.duplicated ? "（幂等重入）" : "")
          );
        } catch (e) {
          this._pushResult(side, false, this.sideText(side) + "抢挂失败（口径甲占位冲突）：" + e.message);
        } finally {
          this.creel.busySide = "";
          await this.loadCreelDiagram();
        }
      },
      async raceBoth() {
        const cid = (this.creel.creelId || "").trim();
        const cone = (this.creel.coneCode || "").trim();
        if (!cid || !cone) {
          this.creel.err = "请填写筒架编号与筒管编号";
          return;
        }
        this.creel.racing = true;
        this.creel.err = "";
        const payload = (side) => ({ creel_id: cid, cone_code: cone, route_side: side });
        // 同一 tick 发出左右两个并发请求，模拟同筒架两路同时伸手抢挂同一只筒管
        const settled = await Promise.allSettled([
          YarnApi.creelHang(payload("left")),
          YarnApi.creelHang(payload("right")),
        ]);
        settled.forEach((item, idx) => {
          const side = idx === 0 ? "left" : "right";
          if (item.status === "fulfilled") {
            const r = item.value;
            this._pushResult(
              side,
              true,
              this.sideText(side) + "占位成功，" + r.cone_code + " 正式挂筒行 #" + r.hang_id
            );
          } else {
            this._pushResult(
              side,
              false,
              this.sideText(side) + "占位失败，事务回滚、正式挂筒行零增：" + item.reason.message
            );
          }
        });
        this.creel.racing = false;
        await this.loadCreelDiagram();
      },
    },
    mounted() {
      this.refreshList();
      this.loadCreelDiagram();
    },
    template: `
      <div class="bench-wrap">
        <div class="master-detail">
          <section class="panel">
            <div class="panel-head">纱批列表</div>
            <div style="padding:10px 12px;border-bottom:1px solid var(--cream-200)">
              <input v-model="search" placeholder="批号 / 色号" style="width:100%;padding:8px;border-radius:8px;border:1px solid var(--cream-200)" />
            </div>
            <ul class="lot-list">
              <li v-for="lot in filteredLots" :key="lot.id"
                  :class="{ selected: lot.id === selectedId }"
                  @click="selectLot(lot.id)">
                <div class="lot-code">{{ lot.lot_code }}</div>
                <div class="lot-meta">{{ lot.color_name }} · {{ statusText(lot.status) }}</div>
              </li>
            </ul>
          </section>
          <section class="panel" v-if="detail">
            <div class="panel-head">批详情与染程时间线</div>
            <div class="detail-grid">
              <div class="detail-card">
                <h3>{{ detail.lot.lot_code }} — {{ detail.lot.color_name }}</h3>
                <div class="kv">
                  <span class="k">混纺</span><span>{{ detail.lot.fiber_blend }}</span>
                  <span class="k">状态</span><span>{{ statusText(detail.lot.status) }}</span>
                  <span class="k">目标捻度</span><span>{{ detail.lot.target_twist_cpm }} cpm</span>
                  <span class="k">含水</span>
                  <span><span :class="moistureClass(detail.lot.moisture_pct)">{{ detail.lot.moisture_pct }}%</span></span>
                  <span class="k">染缸</span><span>{{ detail.lot.vat_code || '—' }}</span>
                  <span class="k">络筒闸门</span>
                  <span>{{ detail.winding_gate.allowed ? '可上络筒' : detail.winding_gate.reason }}</span>
                </div>
                <p class="err" v-if="err">{{ err }}</p>
              </div>
              <div>
                <div class="panel-head" style="border-radius:8px 8px 0 0">垂直时间线</div>
                <ol class="timeline" style="padding:16px 16px 16px 32px;max-height:420px;overflow:auto">
                  <li v-for="ev in timeline" :key="ev.id">
                    <div class="time">{{ ev.occurred_at }}</div>
                    <div class="title">{{ ev.title }}</div>
                    <div>{{ ev.detail }}</div>
                    <div class="lot-meta">{{ ev.event_kind }} · {{ ev.actor }}</div>
                  </li>
                </ol>
              </div>
            </div>
          </section>
          <section class="panel" v-else>
            <div class="panel-head">请选择左侧纱批</div>
          </section>
        </div>

        <section class="panel creel-panel" data-test="creel-panel">
          <div class="panel-head">筒架图 · 同筒架双路抢挂筒（yc_f07 · 口径甲事务互斥）</div>
          <div class="creel-controls">
            <label class="creel-field">筒架编号
              <input v-model="creel.creelId" placeholder="CREEL-F07" />
            </label>
            <label class="creel-field">筒管编号
              <input v-model="creel.coneCode" placeholder="yarncone-07" />
            </label>
            <button class="btn btn-primary" data-test="hang-left"
                    :disabled="creel.busySide === 'left' || creel.racing"
                    @click="hangRoute('left')">左路抢挂</button>
            <button class="btn btn-primary" data-test="hang-right"
                    :disabled="creel.busySide === 'right' || creel.racing"
                    @click="hangRoute('right')">右路抢挂</button>
            <button class="btn btn-race" data-test="race-both"
                    :disabled="creel.racing" @click="raceBoth">
              {{ creel.racing ? '双路争抢中…' : '左右两路同时抢挂' }}
            </button>
            <button class="btn" @click="loadCreelDiagram">刷新筒架图</button>
          </div>
          <p class="err" v-if="creel.err" style="padding:0 16px">{{ creel.err }}</p>

          <div class="creel-rack" v-if="creel.diagram" data-test="creel-rack">
            <div class="creel-beam">
              筒架 <strong>{{ creel.diagram.creel_id }}</strong>
              ｜占位栏：
              <span v-if="creel.diagram.occupancy">
                {{ creel.diagram.occupancy.cone_code }} · {{ sideText(creel.diagram.occupancy.route_side) }}
              </span>
              <span v-else>空</span>
            </div>
            <div class="creel-routes">
              <div v-for="route in creel.diagram.routes" :key="route.side"
                   class="creel-route" :class="route.side"
                   :data-route="route.side">
                <div class="route-label">{{ sideText(route.side) }}（{{ route.side }}）</div>
                <div class="cone-slot">
                  <svg v-for="o in outlinesFor(route.side)" :key="o.hang_id"
                       class="cone-outline" viewBox="0 0 64 104"
                       role="img" :aria-label="o.cone_code"
                       :data-cone="o.cone_code" :data-hang-id="o.hang_id">
                    <path class="cone-body" d="M32 8 C47 24 53 46 51 72 L13 72 C11 46 17 24 32 8 Z" />
                    <ellipse class="cone-top" cx="32" cy="10" rx="10" ry="4" />
                    <path class="cone-wind" d="M15 52 Q32 58 49 52 M14 60 Q32 66 50 60" />
                    <rect class="cone-base" x="11" y="72" width="42" height="9" rx="3" />
                    <text x="32" y="97" text-anchor="middle" class="cone-label">{{ o.cone_code }}</text>
                  </svg>
                  <div v-if="outlinesFor(route.side).length === 0" class="cone-slot-empty">
                    空位 · 无筒管轮廓
                  </div>
                </div>
              </div>
            </div>
            <div class="creel-summary">
              筒架图筒管轮廓数：<strong data-test="cone-outline-count">{{ creel.diagram.cone_count }}</strong>
              ｜口径甲约束：同一只 yarncone-07 只许留一只轮廓、不许挂进两路
            </div>
          </div>

          <ul class="creel-results" v-if="creel.results.length">
            <li v-for="(r, i) in creel.results" :key="i"
                :class="r.ok ? 'result-ok' : 'result-conflict'"
                :data-result-side="r.side">
              {{ r.ok ? '✓' : '✕' }} {{ r.message }}
            </li>
          </ul>
        </section>
      </div>
    `,
  };
})();
