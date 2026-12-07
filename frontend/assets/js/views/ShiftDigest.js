(function () {
  window.ShiftDigest = {
    data() {
      return { board: null, cuts: [], err: "" };
    },
    methods: {
      async load() {
        try {
          const [b, p] = await Promise.all([YarnApi.shiftBoard(), YarnApi.pendingCuts()]);
          this.board = b;
          this.cuts = p.items || [];
        } catch (e) {
          this.err = e.message;
        }
      },
      sideText(side) {
        return side === "left" ? "左路" : "右路";
      },
    },
    mounted() {
      this.load();
    },
    template:
      '<div class="panel">' +
      '<div class="panel-head">班次摘要与裁切口</div>' +
      '<p class="err" v-if="err" style="padding:0 16px">{{ err }}</p>' +
      '<div class="detail-grid" v-if="board">' +
      '<div><h3>在制概况</h3>' +
      '<div class="kv" v-for="(cnt, st) in board.digest.by_status" :key="st">' +
      '<span class="k">{{ st }}</span><span>{{ cnt }} 批</span></div>' +
      '<p>含水偏高 {{ board.digest.moist_high }} 批 · 色牢待回 {{ board.digest.colorfast_wait }} 批</p></div>' +
      '<div><h3>筒架挂筒计数（yc_f07 · 口径甲）</h3>' +
      '<div class="kv" v-if="board.creel_hangs">' +
      '<span class="k">正式挂筒</span><span data-test="creel-formal-count">{{ board.creel_hangs.formal_count }} 只</span>' +
      '<span class="k">影子挂筒条</span><span>{{ board.creel_hangs.shadow_count }} 条（甲口径不产生）</span>' +
      '<span class="k">占用筒架</span><span>{{ board.creel_hangs.occupied_creel_count }} 个</span>' +
      "</div>" +
      '<ul class="creel-hang-list" v-if="board.creel_hangs && board.creel_hangs.latest && board.creel_hangs.latest.length">' +
      '<li v-for="h in board.creel_hangs.latest" :key="h.id">' +
      "{{ h.creel_id }} · {{ h.cone_code }} · {{ sideText(h.route_side) }} · {{ h.state }} · {{ h.outcome }}" +
      "</li></ul>" +
      '<p class="lot-meta">计数与张力台正式挂筒行、纱批工作台筒架图同源：一只筒管只计一次。</p></div>' +
      '<div><h3>待实现裁切（{{ cuts.length }}）</h3>' +
      '<ul style="font-size:0.85rem;max-height:360px;overflow:auto;padding-left:18px">' +
      '<li v-for="c in cuts" :key="c.id">{{ c.label }}</li></ul></div></div></div>',
  };
})();
