(function (global) {
  "use strict";

  const TYPE_COLORS = {
    person: "#8a5a2b",
    place: "#3d6b35",
    organization: "#3b5b7c",
    document: "#6e6259",
  };

  const EDGE_COLORS = {
    semanticky: "#7a3e65",
    pisatel_adresat: "#8a5a2b",
    misto_vydani: "#3d6b35",
    ko_vyskyt: "#b8ae9f",
  };

  function hashString(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) / 4294967295;
  }

  function pointToSegmentDist(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lenSq = dx * dx + dy * dy;
    if (lenSq === 0) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  class ArchivGraph {
    constructor(container, options) {
      this.container = container;
      this.options = options || {};
      this.nodes = [];
      this.edges = [];
      this.nodeMap = new Map();
      this.neighbors = new Map();
      this.mergeIds = new Set();

      this.selectedNodeId = null;
      this.selectedEdgeId = null;
      this.hoverNode = null;
      this.hoverEdge = null;

      this.tx = 0;
      this.ty = 0;
      this.scale = 1;
      this.width = 600;
      this.height = 480;
      this.dpr = Math.max(1, global.devicePixelRatio || 1);
      this.rafId = null;
      this.energy = 0;

      this.container.style.position = "relative";
      this.canvas = document.createElement("canvas");
      this.canvas.style.display = "block";
      this.canvas.style.width = "100%";
      this.canvas.style.height = "100%";
      this.canvas.style.cursor = "grab";

      this.tooltip = document.createElement("div");
      this.tooltip.style.position = "absolute";
      this.tooltip.style.pointerEvents = "none";
      this.tooltip.style.display = "none";
      this.tooltip.style.padding = "4px 8px";
      this.tooltip.style.borderRadius = "6px";
      this.tooltip.style.background = "rgba(43, 38, 32, 0.92)";
      this.tooltip.style.color = "#fff";
      this.tooltip.style.fontSize = "12px";
      this.tooltip.style.whiteSpace = "nowrap";
      this.tooltip.style.zIndex = "5";

      this.container.replaceChildren(this.canvas, this.tooltip);
      this.ctx = this.canvas.getContext("2d");

      this._bindEvents();
      this._resize();
      if (typeof ResizeObserver === "function") {
        this._ro = new ResizeObserver(() => this._resize());
        this._ro.observe(this.container);
      }
    }

    _resize() {
      const rect = this.container.getBoundingClientRect();
      this.width = Math.max(200, Math.floor(rect.width || this.container.clientWidth || 600));
      this.height = Math.max(200, Math.floor(rect.height || this.container.clientHeight || 480));
      this.dpr = Math.max(1, global.devicePixelRatio || 1);
      this.canvas.width = Math.floor(this.width * this.dpr);
      this.canvas.height = Math.floor(this.height * this.dpr);
      this.draw();
    }

    setData(data) {
      const prevPos = new Map();
      this.nodes.forEach((n) => prevPos.set(n.id, { x: n.x, y: n.y }));

      const rawNodes = (data && data.nodes) || [];
      const rawEdges = (data && data.edges) || [];

      const typeOrder = { person: 0, place: 1, organization: 2, document: 3 };
      const total = Math.max(1, rawNodes.length);
      const radiusBase = Math.min(280, Math.max(110, Math.sqrt(total) * 44));

      this.nodes = rawNodes.map((n, idx) => {
        const old = prevPos.get(n.id);
        const angle = (idx / total) * Math.PI * 2 + (typeOrder[n.entity_type] || 0) * 0.4;
        const jitter = (hashString(n.id) - 0.5) * 46;
        const r = radiusBase + jitter;
        const nodeRadius = 7 + Math.min(13, Math.sqrt(n.doc_count || 1) * 4);
        return Object.assign({}, n, {
          x: old ? old.x : Math.cos(angle) * r,
          y: old ? old.y : Math.sin(angle) * r,
          vx: 0,
          vy: 0,
          radius: nodeRadius,
        });
      });

      this.nodeMap = new Map(this.nodes.map((n) => [n.id, n]));
      this.neighbors = new Map(this.nodes.map((n) => [n.id, new Set()]));

      const pairGroups = new Map();
      this.edges = [];
      rawEdges.forEach((e) => {
        const src = this.nodeMap.get(e.source);
        const dst = this.nodeMap.get(e.target);
        if (!src || !dst) return;
        this.neighbors.get(src.id).add(dst.id);
        this.neighbors.get(dst.id).add(src.id);
        const key = src.id < dst.id ? `${src.id}||${dst.id}` : `${dst.id}||${src.id}`;
        if (!pairGroups.has(key)) pairGroups.set(key, []);
        const edgeObj = Object.assign({}, e, { srcNode: src, dstNode: dst, curveOffset: 0 });
        pairGroups.get(key).push(edgeObj);
        this.edges.push(edgeObj);
      });

      pairGroups.forEach((group) => {
        if (group.length <= 1) return;
        const step = 20;
        const start = -((group.length - 1) * step) / 2;
        group.forEach((edgeObj, i) => {
          const sign = edgeObj.srcNode.id < edgeObj.dstNode.id ? 1 : -1;
          edgeObj.curveOffset = (start + i * step) * sign;
        });
      });

      if (this.selectedNodeId && !this.nodeMap.has(this.selectedNodeId)) {
        this.selectedNodeId = null;
      }
      if (this.selectedEdgeId && !this.edges.some((e) => e.id === this.selectedEdgeId)) {
        this.selectedEdgeId = null;
      }

      if (this.rafId) {
        global.cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
      if (this.nodes.length) {
        for (let i = 0; i < 120; i += 1) {
          this._stepPhysics(0.75);
        }
        this.fitView();
        this.energy = 1;
        this._animate();
      } else {
        this.draw();
      }
    }

    setMergeHighlight(idSet) {
      this.mergeIds = new Set(idSet || []);
      this.draw();
    }

    selectNode(id) {
      this.selectedNodeId = id || null;
      this.selectedEdgeId = null;
      this.draw();
    }

    selectEdge(id) {
      this.selectedEdgeId = id || null;
      this.selectedNodeId = null;
      this.draw();
    }

    clearSelection() {
      this.selectedNodeId = null;
      this.selectedEdgeId = null;
      this.draw();
    }

    zoomBy(factor, screenX, screenY) {
      const sx = screenX != null ? screenX : this.width / 2;
      const sy = screenY != null ? screenY : this.height / 2;
      const before = this.screenToWorld(sx, sy);
      this.scale = Math.max(0.18, Math.min(4.5, this.scale * factor));
      const cx = this.width / 2;
      const cy = this.height / 2;
      this.tx = sx - cx - before.x * this.scale;
      this.ty = sy - cy - before.y * this.scale;
      this.draw();
    }

    fitView() {
      if (!this.nodes.length) {
        this.tx = 0;
        this.ty = 0;
        this.scale = 1;
        this.draw();
        return;
      }
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      this.nodes.forEach((n) => {
        minX = Math.min(minX, n.x - n.radius - 28);
        maxX = Math.max(maxX, n.x + n.radius + 28);
        minY = Math.min(minY, n.y - n.radius - 20);
        maxY = Math.max(maxY, n.y + n.radius + 28);
      });
      const spanX = Math.max(80, maxX - minX);
      const spanY = Math.max(80, maxY - minY);
      const pad = 36;
      const scaleX = (this.width - pad * 2) / spanX;
      const scaleY = (this.height - pad * 2) / spanY;
      this.scale = Math.max(0.25, Math.min(1.6, Math.min(scaleX, scaleY)));
      const midX = (minX + maxX) / 2;
      const midY = (minY + maxY) / 2;
      this.tx = -midX * this.scale;
      this.ty = -midY * this.scale;
      this.draw();
    }

    worldToScreen(wx, wy) {
      return {
        x: this.width / 2 + this.tx + wx * this.scale,
        y: this.height / 2 + this.ty + wy * this.scale,
      };
    }

    screenToWorld(sx, sy) {
      return {
        x: (sx - this.width / 2 - this.tx) / this.scale,
        y: (sy - this.height / 2 - this.ty) / this.scale,
      };
    }

    _stepPhysics(alpha) {
      const nodes = this.nodes;
      const nCount = nodes.length;
      if (!nCount) return 0;

      const repulsion = 2400;
      for (let i = 0; i < nCount; i += 1) {
        const a = nodes[i];
        for (let j = i + 1; j < nCount; j += 1) {
          const b = nodes[j];
          let dx = b.x - a.x;
          let dy = b.y - a.y;
          let distSq = dx * dx + dy * dy;
          if (distSq < 16) {
            dx = (hashString(a.id + b.id) - 0.5) * 4 || 1;
            dy = (hashString(b.id + a.id) - 0.5) * 4 || 1;
            distSq = dx * dx + dy * dy;
          }
          const dist = Math.sqrt(distSq);
          const force = (repulsion * alpha) / distSq;
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          a.vx -= fx;
          a.vy -= fy;
          b.vx += fx;
          b.vy += fy;
        }
      }

      this.edges.forEach((e) => {
        const a = e.srcNode;
        const b = e.dstNode;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.max(1, Math.hypot(dx, dy));
        const baseIdeal = e.relation === "ko_vyskyt" ? 138 : (e.predicate ? 132 : 108);
        const ideal = baseIdeal + Math.min(40, (e.weight || 1) * 6);
        const k = e.relation === "ko_vyskyt" ? 0.025 : 0.045;
        const force = (dist - ideal) * k * alpha;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        a.vx += fx;
        a.vy += fy;
        b.vx -= fx;
        b.vy -= fy;
      });

      let totalSpeed = 0;
      nodes.forEach((n) => {
        if (n._pinned) {
          n.vx = 0;
          n.vy = 0;
          return;
        }
        n.vx += -n.x * 0.014 * alpha;
        n.vy += -n.y * 0.014 * alpha;
        n.vx *= 0.8;
        n.vy *= 0.8;
        const speed = Math.hypot(n.vx, n.vy);
        if (speed > 18) {
          n.vx = (n.vx / speed) * 18;
          n.vy = (n.vy / speed) * 18;
        }
        n.x += n.vx;
        n.y += n.vy;
        totalSpeed += speed;
      });
      return totalSpeed / nCount;
    }

    _animate() {
      const avgSpeed = this._stepPhysics(Math.max(0.15, this.energy));
      this.energy *= 0.96;
      this.draw();
      if (avgSpeed > 0.14 && this.energy > 0.04) {
        this.rafId = global.requestAnimationFrame(() => this._animate());
      } else {
        this.rafId = null;
      }
    }

    _edgeControlPoint(edge) {
      const p1 = this.worldToScreen(edge.srcNode.x, edge.srcNode.y);
      const p2 = this.worldToScreen(edge.dstNode.x, edge.dstNode.y);
      const mx = (p1.x + p2.x) / 2;
      const my = (p1.y + p2.y) / 2;
      if (!edge.curveOffset) return { p1, p2, cx: mx, cy: my };
      const dx = p2.x - p1.x;
      const dy = p2.y - p1.y;
      const len = Math.max(1, Math.hypot(dx, dy));
      const off = edge.curveOffset * Math.min(1.4, this.scale);
      return {
        p1,
        p2,
        cx: mx - (dy / len) * off,
        cy: my + (dx / len) * off,
      };
    }

    _nodeAt(sx, sy) {
      for (let i = this.nodes.length - 1; i >= 0; i -= 1) {
        const n = this.nodes[i];
        const p = this.worldToScreen(n.x, n.y);
        const r = n.radius * this.scale + 4;
        if (Math.hypot(sx - p.x, sy - p.y) <= r) return n;
      }
      return null;
    }

    _edgeAt(sx, sy) {
      let best = null;
      let bestDist = 9;
      for (let i = 0; i < this.edges.length; i += 1) {
        const edge = this.edges[i];
        const { p1, p2, cx, cy } = this._edgeControlPoint(edge);
        const midX = edge.curveOffset ? (0.25 * p1.x + 0.5 * cx + 0.25 * p2.x) : ((p1.x + p2.x) / 2);
        const midY = edge.curveOffset ? (0.25 * p1.y + 0.5 * cy + 0.25 * p2.y) : ((p1.y + p2.y) / 2);
        if (edge.predicate && this.scale >= 0.42 && Math.abs(sx - midX) <= 44 && Math.abs(sy - midY) <= 11) {
          const labelDist = Math.hypot((sx - midX) * 0.25, sy - midY);
          if (labelDist < bestDist) {
            bestDist = labelDist;
            best = edge;
            continue;
          }
        }
        let dist;
        if (!edge.curveOffset) {
          dist = pointToSegmentDist(sx, sy, p1.x, p1.y, p2.x, p2.y);
        } else {
          // Aproximace kvadratické Bézierovy křivky dvěma úsečkami (včetně vrcholu uprostřed).
          dist = Math.min(
            pointToSegmentDist(sx, sy, p1.x, p1.y, midX, midY),
            pointToSegmentDist(sx, sy, midX, midY, p2.x, p2.y)
          );
        }
        if (dist < bestDist) {
          bestDist = dist;
          best = edge;
        }
      }
      return best;
    }

    draw() {
      const ctx = this.ctx;
      if (!ctx) return;
      ctx.save();
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      ctx.clearRect(0, 0, this.width, this.height);

      const hasSelection = Boolean(this.selectedNodeId || this.selectedEdgeId);
      const selectedNeighbors = this.selectedNodeId ? this.neighbors.get(this.selectedNodeId) : null;
      const selectedEdge = this.selectedEdgeId ? this.edges.find((e) => e.id === this.selectedEdgeId) : null;

      // Hrany
      this.edges.forEach((edge) => {
        const isActiveEdge = this.selectedEdgeId === edge.id ||
          (this.selectedNodeId && (edge.source === this.selectedNodeId || edge.target === this.selectedNodeId)) ||
          this.hoverEdge === edge;

        const alpha = hasSelection ? (isActiveEdge ? 0.95 : 0.14) : (this.hoverEdge === edge ? 0.95 : 0.65);
        const { p1, p2, cx, cy } = this._edgeControlPoint(edge);
        const baseColor = EDGE_COLORS[edge.relation] || "#999";

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = baseColor;
        ctx.lineWidth = (1.3 + Math.min(4.5, Math.sqrt(edge.weight || 1) * 1.1)) * (isActiveEdge ? 1.35 : 1);
        if (edge.relation === "ko_vyskyt") {
          ctx.setLineDash([5, 4]);
        } else {
          ctx.setLineDash([]);
        }
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        if (edge.curveOffset) {
          ctx.quadraticCurveTo(cx, cy, p2.x, p2.y);
        } else {
          ctx.lineTo(p2.x, p2.y);
        }
        ctx.stroke();

        // Šipka u směrových vztahů
        if (edge.directed) {
          ctx.setLineDash([]);
          const targetR = edge.dstNode.radius * this.scale + 3;
          const refX = edge.curveOffset ? cx : p1.x;
          const refY = edge.curveOffset ? cy : p1.y;
          const ang = Math.atan2(p2.y - refY, p2.x - refX);
          const tipX = p2.x - Math.cos(ang) * targetR;
          const tipY = p2.y - Math.sin(ang) * targetR;
          const arrowLen = Math.max(6, Math.min(11, 7 * Math.sqrt(this.scale)));
          ctx.fillStyle = baseColor;
          ctx.beginPath();
          ctx.moveTo(tipX, tipY);
          ctx.lineTo(tipX - arrowLen * Math.cos(ang - 0.42), tipY - arrowLen * Math.sin(ang - 0.42));
          ctx.lineTo(tipX - arrowLen * Math.cos(ang + 0.42), tipY - arrowLen * Math.sin(ang + 0.42));
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
      });

      // Popisky predikátů na hranách
      this.edges.forEach((edge) => {
        const isFocusedEdge = this.selectedEdgeId === edge.id || this.hoverEdge === edge;
        const isActiveEdge = isFocusedEdge ||
          Boolean(this.selectedNodeId && (edge.source === this.selectedNodeId || edge.target === this.selectedNodeId));
        const showLabel = isFocusedEdge || (Boolean(edge.predicate) && (isActiveEdge || (!hasSelection && this.scale >= 0.42)));
        if (!showLabel) return;

        const rawText = edge.predicate || edge.relation_label || "";
        if (!rawText) return;

        const { p1, p2, cx, cy } = this._edgeControlPoint(edge);
        const midX = edge.curveOffset ? (0.25 * p1.x + 0.5 * cx + 0.25 * p2.x) : ((p1.x + p2.x) / 2);
        const midY = edge.curveOffset ? (0.25 * p1.y + 0.5 * cy + 0.25 * p2.y) : ((p1.y + p2.y) / 2);
        const baseColor = EDGE_COLORS[edge.relation] || "#999";

        const maxLen = isFocusedEdge ? 42 : 26;
        const clipped = rawText.length > maxLen ? `${rawText.slice(0, maxLen - 1)}…` : rawText;
        const suffix = (edge.uncertain && !clipped.includes("[?]")) ? " [?]" : "";
        const label = clipped + suffix;

        ctx.save();
        const fontSize = Math.max(9.5, Math.min(12.5, 10.5 * Math.pow(this.scale, 0.2)));
        ctx.font = `${isFocusedEdge ? "600" : "500"} ${fontSize.toFixed(1)}px -apple-system, "Segoe UI", sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        const tw = ctx.measureText(label).width;
        const padX = 5;
        const bh = fontSize + 5;
        const bx = midX - tw / 2 - padX;
        const by = midY - bh / 2;
        const bw = tw + padX * 2;

        ctx.fillStyle = isFocusedEdge ? "rgba(255, 255, 255, 0.97)" : "rgba(250, 247, 241, 0.91)";
        ctx.strokeStyle = baseColor;
        ctx.lineWidth = isFocusedEdge ? 1.3 : 0.8;
        ctx.beginPath();
        if (typeof ctx.roundRect === "function") {
          ctx.roundRect(bx, by, bw, bh, 4);
        } else {
          ctx.rect(bx, by, bw, bh);
        }
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = edge.relation === "semanticky" ? "#5a2949" : "#3f3830";
        ctx.fillText(label, midX, midY + 0.5);
        ctx.restore();
      });

      // Uzly a popisky
      this.nodes.forEach((node) => {
        const isSelected = this.selectedNodeId === node.id ||
          (selectedEdge && (selectedEdge.source === node.id || selectedEdge.target === node.id));
        const isNeighbor = Boolean(selectedNeighbors && selectedNeighbors.has(node.id));
        const isHovered = this.hoverNode === node;
        const isMerge = this.mergeIds.has(node.id);
        const dimmed = hasSelection && !isSelected && !isNeighbor;

        const p = this.worldToScreen(node.x, node.y);
        const r = Math.max(5, node.radius * this.scale);
        const color = TYPE_COLORS[node.entity_type] || "#6e6259";

        ctx.save();
        ctx.globalAlpha = dimmed ? 0.22 : 1;

        if (isMerge) {
          ctx.beginPath();
          ctx.arc(p.x, p.y, r + 5, 0, Math.PI * 2);
          ctx.strokeStyle = "#c0392b";
          ctx.lineWidth = 2.4;
          ctx.setLineDash([4, 3]);
          ctx.stroke();
          ctx.setLineDash([]);
        }

        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.lineWidth = isSelected || isHovered ? 2.8 : 1.5;
        ctx.strokeStyle = isSelected || isHovered ? "#2b2620" : "#ffffff";
        ctx.stroke();

        // Popisek uzlu
        if (!dimmed || isSelected || isNeighbor) {
          const fontSize = Math.max(10.5, Math.min(14, 11.5 * Math.pow(this.scale, 0.25)));
          ctx.font = `${isSelected ? "600" : "500"} ${fontSize.toFixed(1)}px -apple-system, "Segoe UI", sans-serif`;
          ctx.textAlign = "center";
          ctx.textBaseline = "top";
          const label = node.label.length > 30 ? `${node.label.slice(0, 28)}…` : node.label;
          const tw = ctx.measureText(label).width;
          const ly = p.y + r + 4;
          ctx.fillStyle = "rgba(250, 247, 241, 0.88)";
          ctx.fillRect(p.x - tw / 2 - 4, ly - 1, tw + 8, fontSize + 3);
          ctx.fillStyle = "#2b2620";
          ctx.fillText(label, p.x, ly);
        }
        ctx.restore();
      });

      ctx.restore();
    }

    _bindEvents() {
      let dragNode = null;
      let panning = false;
      let startX = 0;
      let startY = 0;
      let startTx = 0;
      let startTy = 0;
      let moved = 0;

      const relCoords = (ev) => {
        const rect = this.canvas.getBoundingClientRect();
        return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
      };

      this.canvas.addEventListener("mousedown", (ev) => {
        const pos = relCoords(ev);
        startX = pos.x;
        startY = pos.y;
        moved = 0;
        const hitNode = this._nodeAt(pos.x, pos.y);
        if (hitNode) {
          dragNode = hitNode;
          dragNode._pinned = true;
          this.canvas.style.cursor = "grabbing";
        } else {
          panning = true;
          startTx = this.tx;
          startTy = this.ty;
          this.canvas.style.cursor = "grabbing";
        }
      });

      this._onMove = (ev) => {
        const pos = relCoords(ev);
        if (dragNode) {
          moved = Math.max(moved, Math.hypot(pos.x - startX, pos.y - startY));
          if (moved > 3) {
            const w = this.screenToWorld(pos.x, pos.y);
            dragNode.x = w.x;
            dragNode.y = w.y;
            this.draw();
          }
          return;
        }
        if (panning) {
          moved = Math.max(moved, Math.hypot(pos.x - startX, pos.y - startY));
          this.tx = startTx + (pos.x - startX);
          this.ty = startTy + (pos.y - startY);
          this.draw();
          return;
        }
        const rect = this.canvas.getBoundingClientRect();
        if (ev.clientX < rect.left || ev.clientX > rect.right || ev.clientY < rect.top || ev.clientY > rect.bottom) {
          if (this.hoverNode || this.hoverEdge) {
            this.hoverNode = null;
            this.hoverEdge = null;
            this.tooltip.style.display = "none";
            this.draw();
          }
          return;
        }

        const hn = this._nodeAt(pos.x, pos.y);
        const he = hn ? null : this._edgeAt(pos.x, pos.y);
        const changed = hn !== this.hoverNode || he !== this.hoverEdge;
        this.hoverNode = hn;
        this.hoverEdge = he;
        this.canvas.style.cursor = hn || he ? "pointer" : "grab";
        if (hn) {
          this.tooltip.textContent = `${hn.label} (${hn.doc_count} listin) · Shift+klik pro sloučení`;
          this.tooltip.style.left = `${Math.min(this.width - 180, pos.x + 12)}px`;
          this.tooltip.style.top = `${Math.max(8, pos.y - 26)}px`;
          this.tooltip.style.display = "block";
        } else if (he) {
          const arrow = he.directed ? "→" : "—";
          const firstQuote = he.documents && he.documents[0] && he.documents[0].quote;
          const quotePart = firstQuote ? ` · „${firstQuote.length > 46 ? firstQuote.slice(0, 45) + "…" : firstQuote}“` : "";
          this.tooltip.textContent = `${he.source_label} ${arrow} ${he.target_label} (${he.relation_label}, ${he.weight}×)${quotePart}`;
          this.tooltip.style.left = `${Math.min(this.width - 260, pos.x + 12)}px`;
          this.tooltip.style.top = `${Math.max(8, pos.y - 26)}px`;
          this.tooltip.style.display = "block";
        } else {
          this.tooltip.style.display = "none";
        }
        if (changed) this.draw();
      };

      this._onUp = (ev) => {
        if (!dragNode && !panning) return;
        const pos = relCoords(ev);
        if (dragNode) {
          dragNode._pinned = false;
          if (moved <= 4) {
            if (ev.shiftKey && this.options.onToggleMerge) {
              this.options.onToggleMerge(dragNode);
            } else {
              this.selectNode(dragNode.id);
              if (this.options.onSelectNode) this.options.onSelectNode(dragNode);
            }
          }
          dragNode = null;
          this.canvas.style.cursor = "pointer";
          return;
        }
        panning = false;
        this.canvas.style.cursor = "grab";
        if (moved <= 4) {
          const hitEdge = this._edgeAt(pos.x, pos.y);
          if (hitEdge) {
            this.selectEdge(hitEdge.id);
            if (this.options.onSelectEdge) this.options.onSelectEdge(hitEdge);
          } else {
            this.clearSelection();
            if (this.options.onClearSelection) this.options.onClearSelection();
          }
        }
      };

      global.addEventListener("mousemove", this._onMove);
      global.addEventListener("mouseup", this._onUp);

      this.canvas.addEventListener("wheel", (ev) => {
        ev.preventDefault();
        const pos = relCoords(ev);
        this.zoomBy(ev.deltaY < 0 ? 1.14 : 1 / 1.14, pos.x, pos.y);
      }, { passive: false });
    }
  }

  global.ArchivGraph = ArchivGraph;
})(window);
