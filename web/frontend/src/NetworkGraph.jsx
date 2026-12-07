import { useEffect, useRef, useState } from "react";

// Okabe-Ito-inspired colors chosen to stay distinguishable for common forms
// of color-vision deficiency. The legend labels remain visible so color is
// not the only cue for a user or interaction type.
const COLORBLIND_PALETTE = {
  orange: "#e69f00",
  skyBlue: "#56b4e9",
  blue: "#0072b2",
  purple: "#cc79a7",
  green: "#009e73",
  yellow: "#f0e442",
  vermillion: "#d55e00",
  violet: "#8f7ac8",
};

export const NETWORK_USER_COLORS = {
  normal: COLORBLIND_PALETTE.skyBlue,
  bad: COLORBLIND_PALETTE.orange,
};

// Normal and Bad actor already use the interaction palette's sky blue and
// orange. Assign its remaining interaction colors first, then continue through
// the extended color-blind-friendly palette without repeating a color until
// every option has been used.
const ADDITIONAL_USER_COLORS = [
  COLORBLIND_PALETTE.green,
  COLORBLIND_PALETTE.blue,
  COLORBLIND_PALETTE.purple,
  COLORBLIND_PALETTE.yellow,
  COLORBLIND_PALETTE.vermillion,
  COLORBLIND_PALETTE.violet,
];
const assignedUserColors = new Map(Object.entries(NETWORK_USER_COLORS));

const userTypeCodes = new Map();

function userTypeCode(type) {
  if (!userTypeCodes.has(type)) userTypeCodes.set(type, userTypeCodes.size);
  return userTypeCodes.get(type);
}

function orderedUserTypes(types, configuredOrder = []) {
  const presentTypes = new Set(types);
  const orderedTypes = configuredOrder.filter((type) => presentTypes.delete(type));
  return [...orderedTypes, ...presentTypes];
}

export function networkUserColors(types, configuredOrder = []) {
  const colors = {};
  const usedColors = new Set();
  for (const type of orderedUserTypes(types, configuredOrder)) {
    let color = assignedUserColors.get(type);
    if (!color || usedColors.has(color)) {
      color = ADDITIONAL_USER_COLORS.find((candidate) => !usedColors.has(candidate))
        || ADDITIONAL_USER_COLORS[usedColors.size % ADDITIONAL_USER_COLORS.length];
      assignedUserColors.set(type, color);
    }
    colors[type] = color;
    usedColors.add(color);
  }
  return colors;
}

function formatUserType(type) {
  if (type === "normal") return "Normal user";
  if (type === "bad") return "bad actor";
  return type.replaceAll(/[_-]+/g, " ");
}

const ACTION_TYPE_COLORS = {
  like: `${COLORBLIND_PALETTE.orange}80`, // reduced alpha because likes are especially dense
  post: `${COLORBLIND_PALETTE.skyBlue}ff`,
  repost: `${COLORBLIND_PALETTE.blue}ff`,
  reply: `${COLORBLIND_PALETTE.purple}ff`,
  quote: `${COLORBLIND_PALETTE.green}ff`,
};

const ACTION_TYPE_CODES = Object.fromEntries(
  Object.keys(ACTION_TYPE_COLORS).map((type, index) => [type, index]),
);
const ACTION_TYPE_DOMAIN = Object.values(ACTION_TYPE_CODES);

export const NETWORK_ACTION_COLORS = Object.fromEntries(
  Object.entries(ACTION_TYPE_COLORS).map(([key, value]) => [key, value.slice(0, 7)]),
);

const DEFAULT_LINK_DISTANCE = 5;
const DEFAULT_NODE_SIZE_SCALE = 1;
const DEFAULT_EDGE_WIDTH_SCALE = 0.24;
const EDGE_FILTERED_NODE_OPACITY = 0.3;
const DEFAULT_EDGE_OPACITY_SCALE = 0.3;
// The output range caps visual size without capping degree values. Scaling the
// full log-weighted-degree domain keeps the most connected node distinguishable.
// Helios interprets these values as node diameters. A broad-but-bounded range
// is needed because the logarithmic transform compresses medium and high
// degrees; the bounded diameter range keeps hubs distinct without crowding.
const NODE_SIZE_RANGE = [0.5, 10];
const EDGE_WIDTH_RANGE = [1.1, 3.2];
const CONNECTED_NETWORK_FRAME_COVERAGE = 0.95;
const CONNECTED_NETWORK_FRAME_PADDING = 0.05;
const CAMERA_ZOOM_FACTOR = 1.4;
const NEW_NODE_SEED_JITTER = 0.5;
// Helios defaults to a minimum 3D camera distance of 10 / 3, which makes its
// zoom stop while the network is still relatively far away. Keep the camera
// above the 0.1 near clipping plane while allowing a closer inspection.
const MIN_CAMERA_DISTANCE = 0.5;
const EDGE_CLICK_SEARCH_DIRECTIONS = 8;

function NetworkGraph({ graph, selection, userTypeOrder, onSelectionChange }) {
  const containerRef = useRef(null);
  const heliosRef = useRef(null);
  const networkRef = useRef(null);
  const graphRef = useRef(null);
  const nodeIndexesRef = useRef(new Map());
  const edgeIndexesRef = useRef(new Map());
  const nodeTypesByIdRef = useRef(new Map());
  const nodesByIndexRef = useRef(new Map());
  const edgesByIndexRef = useRef(new Map());
  const hoveredNodeIndexRef = useRef(null);
  const hoveredEdgeIndexRef = useRef(null);
  const latestGraphRef = useRef(graph);
  const legendIndexesRef = useRef({ nodes: new Map(), edges: new Map() });
  const linkDistanceRef = useRef(DEFAULT_LINK_DISTANCE);
  const nodeSizeScaleRef = useRef(DEFAULT_NODE_SIZE_SCALE);
  const edgeWidthScaleRef = useRef(DEFAULT_EDGE_WIDTH_SCALE);
  const hiddenNodeTypesRef = useRef(new Set());
  const hiddenEdgeTypesRef = useRef(new Set());
  const filteredNodeIndexesRef = useRef(new Set());
  const [renderError, setRenderError] = useState("");
  const [ready, setReady] = useState(false);
  const [linkDistance, setLinkDistance] = useState(DEFAULT_LINK_DISTANCE);
  const [nodeSizeScale, setNodeSizeScale] = useState(DEFAULT_NODE_SIZE_SCALE);
  const [edgeWidthScale, setEdgeWidthScale] = useState(DEFAULT_EDGE_WIDTH_SCALE);
  const [hiddenNodeTypes, setHiddenNodeTypes] = useState([]);
  const [hiddenEdgeTypes, setHiddenEdgeTypes] = useState([]);
  const [showLegend, setShowLegend] = useState(true);
  const [showControls, setShowControls] = useState(true);

  latestGraphRef.current = graph;

  function setGraphCursor(cursor) {
    const canvas = containerRef.current?.querySelector("canvas");
    if (canvas) canvas.style.cursor = cursor;
  }

  function restoreGraphCursor() {
    setGraphCursor(
      hoveredNodeIndexRef.current !== null || hoveredEdgeIndexRef.current !== null
        ? "pointer"
        : "grab",
    );
  }

  async function findNearbyVisibleEdge(helios, x, y) {
    // Helios exposes only single-pixel edge picking. Reuse its already-rendered
    // index buffer after a miss to give edges a small screen-space click target.
    const tracker = helios?.indexPickingTracker;
    if (!tracker?.pick || !Number.isFinite(x) || !Number.isFinite(y)) return null;
    const maximumRadius = Math.round(5 + (3 * edgeWidthScaleRef.current));
    for (let radius = 2; radius <= maximumRadius; radius += 2) {
      for (let direction = 0; direction < EDGE_CLICK_SEARCH_DIRECTIONS; direction += 1) {
        const angle = (direction / EDGE_CLICK_SEARCH_DIRECTIONS) * Math.PI * 2;
        const picked = await tracker.pick(
          x + (Math.cos(angle) * radius),
          y + (Math.sin(angle) * radius),
        );
        const index = Number(picked?.edge);
        const edge = edgesByIndexRef.current.get(index);
        if (edge && edgeIsVisible(edge)) {
          return { index, edge };
        }
      }
    }
    return null;
  }

  useEffect(() => {
    if (selection) return;
    const helios = heliosRef.current;
    helios?.getBehavior("selection")?.clearSelection();
    helios?.getBehavior("hover")?.clearNodeHover({ silent: true, force: true });
    helios?.getBehavior("hover")?.clearEdgeHover({ silent: true, force: true });
    hoveredNodeIndexRef.current = null;
    hoveredEdgeIndexRef.current = null;
    restoreGraphCursor();
  }, [selection]);

  function updateExistingGraph(nextGraph) {
    const helios = heliosRef.current;
    const network = networkRef.current;
    const previousGraph = graphRef.current;
    if (!helios || !network || !previousGraph) return false;

    const nextNodes = nextGraph.nodes || [];
    const nextEdges = nextGraph.edges || [];
    const nextNodesById = new Map(nextNodes.map((node) => [node.id, node]));
    const nextEdgesById = new Map(nextEdges.map((edge) => [edge.id, edge]));
    // The API returns a rolling edge window. Keep the existing Helios graph
    // while that window grows; a later full rebuild handles window eviction.
    if (
      previousGraph.nodes.some((node) => !nextNodesById.has(node.id))
      || previousGraph.edges.some((edge) => !nextEdgesById.has(edge.id))
    ) {
      return false;
    }

    const addedNodes = nextNodes.filter((node) => !nodeIndexesRef.current.has(node.id));
    if (addedNodes.length) {
      // Use Helios' public mutators so its visual attribute buffers are
      // initialized before the renderer sees the new topology. Seed each new
      // node near an existing neighbor so refreshes do not make nodes fly in
      // from the edge of the layout.
      const addedNodeIds = new Set(addedNodes.map((node) => node.id));
      const neighborIndexes = new Map(addedNodes.map((node) => [node.id, []]));
      for (const edge of nextEdges) {
        if (addedNodeIds.has(edge.source) && nodeIndexesRef.current.has(edge.target)) {
          neighborIndexes.get(edge.source).push(nodeIndexesRef.current.get(edge.target));
        }
        if (addedNodeIds.has(edge.target) && nodeIndexesRef.current.has(edge.source)) {
          neighborIndexes.get(edge.target).push(nodeIndexesRef.current.get(edge.source));
        }
      }
      const indexes = helios.addNodes(addedNodes.length, (createdIndexes, visuals) => {
        const positions = visuals.nodePositions;
        addedNodes.forEach((node, addedIndex) => {
          const neighbors = neighborIndexes.get(node.id) || [];
          const center = neighbors.reduce(
            (sum, neighborIndex) => {
              const offset = Number(neighborIndex) * 3;
              sum[0] += positions[offset] || 0;
              sum[1] += positions[offset + 1] || 0;
              sum[2] += positions[offset + 2] || 0;
              return sum;
            },
            [0, 0, 0],
          );
          const divisor = Math.max(1, neighbors.length);
          // 2.399... is the golden angle (137.5) in radians used for node seed placement
          const angle = Number(createdIndexes[addedIndex]) * 2.399963229728653;
          const offset = Number(createdIndexes[addedIndex]) * 3;
          positions[offset] = (center[0] / divisor) + (Math.cos(angle) * NEW_NODE_SEED_JITTER);
          positions[offset + 1] = (center[1] / divisor) + (Math.sin(angle) * NEW_NODE_SEED_JITTER);
          positions[offset + 2] = center[2] / divisor;
        });
      });
      addedNodes.forEach((node, index) => nodeIndexesRef.current.set(node.id, Number(indexes[index])));
    }

    const addedEdges = nextEdges.filter(
      (edge) => !edgeIndexesRef.current.has(edge.id)
        && nodeIndexesRef.current.has(edge.source)
        && nodeIndexesRef.current.has(edge.target),
    );
    if (addedEdges.length) {
      const edgeIndexes = helios.addEdges(
        addedEdges.map((edge) => [nodeIndexesRef.current.get(edge.source), nodeIndexesRef.current.get(edge.target)]),
      );
      addedEdges.forEach((edge, index) => edgeIndexesRef.current.set(edge.id, Number(edgeIndexes[index])));
    }

    const allNodes = [...previousGraph.nodes, ...addedNodes];
    const allEdges = [...previousGraph.edges, ...addedEdges];
    const currentNodes = allNodes.map(
      (node) => nextNodesById.get(node.id) ?? node,
    );
    const currentEdges = allEdges.map(
      (edge) => nextEdgesById.get(edge.id) ?? edge,
    );
    writeGraphAttributes(
      network,
      currentNodes,
      currentEdges,
      nodeIndexesRef.current,
      edgeIndexesRef.current,
      hiddenNodeTypesRef.current,
      hiddenEdgeTypesRef.current,
    );
    configureMeasureMappers(helios, currentNodes, currentEdges);
    nodesByIndexRef.current = itemsByNetworkIndex(currentNodes, nodeIndexesRef.current);
    edgesByIndexRef.current = itemsByNetworkIndex(currentEdges, edgeIndexesRef.current);
    nodeTypesByIdRef.current = new Map(
      currentNodes.map((node) => [node.id, node.userType]),
    );
    if (currentEdges.length) {
      helios.behavior.mappers.setChannelConfig("edge", "color", {
        type: "categorical",
        attributes: "actionTypeCode",
        domain: ACTION_TYPE_DOMAIN,
        range: Object.values(ACTION_TYPE_COLORS),
        defaultValue: "#b7c4ceff",
      });
    }

    graphRef.current = {
      ...nextGraph,
      nodes: currentNodes,
      edges: currentEdges,
    };
    legendIndexesRef.current = {
      nodes: groupIndexes(
        currentNodes,
        currentNodes.map((node) => nodeIndexesRef.current.get(node.id)),
        "userType",
        network.nodeCount,
      ),
      edges: groupIndexes(
        currentEdges,
        currentEdges.map((edge) => edgeIndexesRef.current.get(edge.id)),
        "actionType",
        network.edgeCount,
      ),
    };
    helios._clearHighlightSource?.("dashboard:legend-hover");
    configureVisibilityMappers(helios, currentNodes, userTypeOrder);
    filteredNodeIndexesRef.current = updateFilteredNodeStates(
      helios,
      currentNodes,
      currentEdges,
      nodeIndexesRef.current,
      hiddenNodeTypesRef.current,
      hiddenEdgeTypesRef.current,
      filteredNodeIndexesRef.current,
    );
    // addNodes already requests a layout reheat. Only request one here when
    // an update added edges between nodes that were already present.
    if (!addedNodes.length && addedEdges.length) {
      helios.behavior.layout.reheat("dashboard-network-update");
    }
    // Keep tracking the connected network's center without changing camera
    // distance. Manual camera interaction disables Helios' follow mode, so do
    // not turn it back on during a later refresh if the user moved the view.
    if (helios.cameraControls?.().followTarget === true) {
      helios.cameraFollowNodes(
        connectedNodeIndexes(currentEdges, nodeIndexesRef.current),
        { animate: true, durationMs: 400, zoomScale: 1 },
      );
    }
    return true;
  }

  useEffect(() => {
    let cancelled = false;
    let helios = null;
    let network = null;
    let frameTimer = null;
    const eventUnsubscribers = [];

    function disposeGraph() {
      for (const unsubscribe of eventUnsubscribers.splice(0)) unsubscribe?.();
      const activeHelios = helios || heliosRef.current;
      const activeNetwork = network || networkRef.current;
      if (activeHelios) {
        activeHelios._clearHighlightSource?.("dashboard:legend-hover");
        activeHelios._clearHighlightSource?.("dashboard:node-legend-click");
        activeHelios._clearHighlightSource?.("dashboard:edge-legend-click");
        activeHelios.destroy();
        helios = null;
        network = null;
        heliosRef.current = null;
        networkRef.current = null;
      } else if (activeNetwork) {
        activeNetwork.dispose();
        network = null;
      }
      nodeIndexesRef.current.clear();
      edgeIndexesRef.current.clear();
      nodesByIndexRef.current.clear();
      edgesByIndexRef.current.clear();
      nodeTypesByIdRef.current.clear();
      hoveredNodeIndexRef.current = null;
      hoveredEdgeIndexRef.current = null;
      filteredNodeIndexesRef.current.clear();
      legendIndexesRef.current = { nodes: new Map(), edges: new Map() };
      graphRef.current = null;
    }

    async function mountGraph() {
      if (updateExistingGraph(graph)) {
        setRenderError("");
        return;
      }
      if (heliosRef.current || networkRef.current) disposeGraph();
      setReady(false);
      setRenderError("");
      setHiddenNodeTypes([]);
      hiddenNodeTypesRef.current = new Set();
      hiddenEdgeTypesRef.current = new Set();
      filteredNodeIndexesRef.current = new Set();
      setHiddenEdgeTypes([]);
      onSelectionChange?.(null);
      const container = containerRef.current;
      if (!container || !graph?.nodes?.length) return;

      try {
        const [{ default: HeliosNetwork }, { Helios, EVENTS }] = await Promise.all([
          import("helios-network"),
          import("helios-web"),
        ]);
        if (cancelled) return;

        const nodeIndex = new Map(graph.nodes.map((node, index) => [node.id, index]));
        const visibleEdges = graph.edges.filter(
          (edge) => nodeIndex.has(edge.source) && nodeIndex.has(edge.target),
        );

        network = await HeliosNetwork.create({
          directed: true,
          initialNodes: graph.nodes.length,
          initialEdges: visibleEdges.length,
        });
        if (cancelled) {
          network.dispose();
          if (networkRef.current === network) networkRef.current = null;
          network = null;
          return;
        }
        networkRef.current = network;
        const edgeIds = visibleEdges.length
          ? network.addEdges(
              visibleEdges.map((edge) => [nodeIndex.get(edge.source), nodeIndex.get(edge.target)]),
            )
          : [];
        legendIndexesRef.current = {
          nodes: groupIndexes(graph.nodes, graph.nodes.map((_, index) => index), "userType", graph.nodes.length),
          edges: groupIndexes(visibleEdges, edgeIds, "actionType", visibleEdges.length),
        };
        nodeIndexesRef.current = new Map(graph.nodes.map((node, index) => [node.id, index]));
        edgeIndexesRef.current = new Map(
          visibleEdges.map((edge, index) => [edge.id, Number(edgeIds[index])]),
        );
        writeGraphAttributes(
          network,
          graph.nodes,
          visibleEdges,
          nodeIndexesRef.current,
          edgeIndexesRef.current,
          hiddenNodeTypesRef.current,
          hiddenEdgeTypesRef.current,
        );
        nodesByIndexRef.current = itemsByNetworkIndex(graph.nodes, nodeIndexesRef.current);
        edgesByIndexRef.current = itemsByNetworkIndex(visibleEdges, edgeIndexesRef.current);
        nodeTypesByIdRef.current = new Map(
          graph.nodes.map((node) => [node.id, node.userType]),
        );

        if (cancelled) {
          network.dispose();
          network = null;
          return;
        }

        helios = new Helios(network, {
          container,
          mode: "3d",
          ui: false,
          quickControls: false,
          legends: { enabled: false },
          // The graph is framed explicitly after initial layout. Automatic
          // fitting on every data mutation makes refreshes look like zooms.
          camera: { autoFit: false, largeNetworkStartupFit: false },
          transparencyModeEdges: "alpha",
          clearColor: "#09101c",
          // Helios promotes selected/highlighted items in its render buffers by
          // default. Keeping the native order fixed prevents categorical edge
          // colors and picking IDs from drifting during legend interaction.
          interactionRenderOrder: false,
        });
        await helios.ready;
        if (cancelled) {
          helios.destroy();
          if (heliosRef.current === helios) heliosRef.current = null;
          if (networkRef.current === network) networkRef.current = null;
          network?.dispose?.();
          helios = null;
          network = null;
          return;
        }
        if (helios.renderer?.camera) {
          helios.renderer.camera.minDistance = MIN_CAMERA_DISTANCE;
        }

        helios.behavior.layout.parameters({
          linkDistance: linkDistanceRef.current,
          kRepulsion: 2.2,
          kAttraction: 0.25,
          kGravity: 0.0003,
        });
        helios.behavior.layout.reheat("dashboard-initial-spacing");

        const actionCategories = {
          domain: ACTION_TYPE_DOMAIN,
          range: Object.values(ACTION_TYPE_COLORS),
        };
        configureMeasureMappers(helios, graph.nodes, visibleEdges);
        configureVisibilityMappers(helios, graph.nodes, userTypeOrder);
        if (visibleEdges.length) {
          helios.behavior.mappers.setChannelConfig("edge", "color", {
            type: "categorical",
            attributes: "actionTypeCode",
            domain: actionCategories.domain,
            range: actionCategories.range,
            defaultValue: "#b7c4ceff",
          });
        }
        helios.behavior.appearance.appearance({
          background: "#09101c",
          nodeSizeScale: nodeSizeScaleRef.current,
          nodeOpacityScale: 1,
          edgeWidthScale: edgeWidthScaleRef.current,
          edgeOpacityScale: DEFAULT_EDGE_OPACITY_SCALE,
          shadedEnabled: true,
          shadedNodes: true,
          shadedEdges: false,
        });
        helios.behavior.labels.labels({
          enabled: true,
          source: "label",
          selectionMode: "selected-only",
          maxVisible: 40,
          fill: "#eef4f1",
          outlineColor: "#09101c",
        });
        helios.useBehavior("selection", {
          nodeClick: true,
          edgeClick: true,
          selectedConnectedEdges: true,
          pickingResolutionScale: 1,
          pickingMaxFps: 30,
        });
        helios.nodeStateStyle("HIGHLIGHTED", {
          sizeMul: 1,
          opacityMul: 1,
          outlineMul: 1,
          discard: false,
          forceMaxAlpha: true,
          colorMul: [1, 1, 1, 1],
          colorAdd: [0.14, 0.14, 0.14, 0],
        });
        helios.nodeStateStyle(
          "FILTERED",
          unhighlightedNodeStyle(EDGE_FILTERED_NODE_OPACITY),
        );
        // Legend highlighting should emphasize edges without replacing the
        // action-type color supplied by the categorical edge mapper.
        helios.edgeStateStyle("HIGHLIGHTED", {
          widthMul: 1.35,
          opacityMul: 2.2,
          discard: false,
          forceMaxAlpha: false,
          colorMul: [1, 1, 1, 1],
          colorAdd: [0, 0, 0, 0],
        });
        helios.edgeStateStyle("SELECTED", {
          widthMul: 1.5,
          opacityMul: 2.5,
          discard: false,
          forceMaxAlpha: false,
          colorMul: [1, 1, 1, 1],
          colorAdd: [0, 0, 0, 0],
        });
        helios.edgeHoverStyle({
          widthMul: 1.35,
          opacityMul: 2.2,
          discard: false,
          forceMaxAlpha: false,
          colorMul: [1, 1, 1, 1],
          colorAdd: [0, 0, 0, 0],
        });
        helios.nodeStateStyle("SELECTED", {
          sizeMul: 1,
          opacityMul: 1,
          outlineMul: 1,
          discard: false,
          forceMaxAlpha: true,
          colorMul: [1, 1, 1, 1],
          colorAdd: [0.18, 0.18, 0.18, 0],
        });
        helios.getBehavior("hover")?.update({
          otherHighlightNodeStyle: unhighlightedNodeStyle(1),
        });
        // SelectionBehavior intentionally uses a low-resolution picking buffer
        // by default. Use full resolution and tolerate a small amount of
        // pointer movement so dense nodes and thin edges remain clickable.
        const pickingOptions = {
          resolutionScale: 1,
          maxFps: 30,
          hoverEnabled: true,
          clickMoveTolerancePx: 8,
          suppressClickAfterWheelMs: 80,
        };
        helios.enableNodePicking(pickingOptions);
        helios.enableEdgePicking(pickingOptions);
        const graphCanvas = container.querySelector("canvas");
        if (graphCanvas) {
          const handlePointerDown = () => {
            if (hoveredNodeIndexRef.current === null && hoveredEdgeIndexRef.current === null) {
              setGraphCursor("grabbing");
            }
          };
          const handlePointerEnd = () => restoreGraphCursor();
          graphCanvas.addEventListener("pointerdown", handlePointerDown);
          graphCanvas.addEventListener("pointerup", handlePointerEnd);
          graphCanvas.addEventListener("pointercancel", handlePointerEnd);
          graphCanvas.style.cursor = "grab";
          eventUnsubscribers.push(() => {
            graphCanvas.removeEventListener("pointerdown", handlePointerDown);
            graphCanvas.removeEventListener("pointerup", handlePointerEnd);
            graphCanvas.removeEventListener("pointercancel", handlePointerEnd);
          });
        }
        eventUnsubscribers.push(
          helios.on(EVENTS.NODE_CLICK, ({ detail }) => {
            const index = Number(detail?.index);
            const node = nodesByIndexRef.current.get(index);
            if (node && !filteredNodeIndexesRef.current.has(index)) {
              onSelectionChange?.({ kind: "node", item: node });
            } else {
              helios.getBehavior("selection")?.clearSelection();
              onSelectionChange?.(null);
            }
          }),
          helios.on(EVENTS.EDGE_CLICK, ({ detail }) => {
            const edge = edgesByIndexRef.current.get(Number(detail?.index));
            if (edge && edgeIsVisible(edge)) {
              onSelectionChange?.({ kind: "edge", item: edge });
            } else {
              helios.getBehavior("selection")?.clearSelection();
              onSelectionChange?.(null);
            }
          }),
          helios.on(EVENTS.NODE_HOVER, ({ detail }) => {
            const index = Number(detail?.index);
            if (detail?.state === "in") {
              hoveredEdgeIndexRef.current = null;
              hoveredNodeIndexRef.current = index;
              setGraphCursor("pointer");
            } else if (detail?.state === "out" && hoveredNodeIndexRef.current === index) {
              hoveredNodeIndexRef.current = null;
              restoreGraphCursor();
            }
            if (
              detail?.state === "in"
              && filteredNodeIndexesRef.current.has(index)
            ) {
              hoveredNodeIndexRef.current = null;
              helios.getBehavior("hover")?.clearNodeHover({ silent: true, force: true });
              restoreGraphCursor();
            }
          }),
          helios.on(EVENTS.EDGE_HOVER, ({ detail }) => {
            const index = Number(detail?.index);
            const edge = edgesByIndexRef.current.get(index);
            if (
              detail?.state === "in"
              && edge
              && !edgeIsVisible(edge)
            ) {
              hoveredEdgeIndexRef.current = null;
              helios.getBehavior("hover")?.clearEdgeHover({ silent: true, force: true });
              restoreGraphCursor();
            } else if (detail?.state === "in" && edge) {
              hoveredNodeIndexRef.current = null;
              hoveredEdgeIndexRef.current = index;
              setGraphCursor("pointer");
            } else if (detail?.state === "out" && hoveredEdgeIndexRef.current === index) {
              hoveredEdgeIndexRef.current = null;
              restoreGraphCursor();
            }
          }),
          helios.on(EVENTS.GRAPH_CLICK, async ({ detail }) => {
            if (detail?.kind !== "node" && detail?.kind !== "edge") {
              const hoveredIndex = hoveredEdgeIndexRef.current;
              const hoveredEdge = edgesByIndexRef.current.get(hoveredIndex);
              const nearby = hoveredEdge && edgeIsVisible(hoveredEdge)
                ? { index: hoveredIndex, edge: hoveredEdge }
                : await findNearbyVisibleEdge(helios, Number(detail?.x), Number(detail?.y));
              if (nearby && heliosRef.current === helios) {
                helios.getBehavior("selection")?.selectEdges(
                  [nearby.index],
                  { mode: "replace" },
                );
                onSelectionChange?.({ kind: "edge", item: nearby.edge });
              } else if (heliosRef.current === helios) {
                onSelectionChange?.(null);
              }
            }
          }),
        );
        // Isolated nodes can drift far from the useful topology and force the
        // camera to zoom out. Fit to nodes participating in at least one edge
        // so the connected network remains the visual focus.
        const connectedFrameNodeIndexes = connectedNodeIndexes(
          visibleEdges,
          nodeIndexesRef.current,
        );
        const connectedFrameOptions = connectedFrameNodeIndexes.length
          ? {
              nodeIndices: connectedFrameNodeIndexes,
              // Focus on the central 85% of connected positions rather than
              // letting a few long connected tails dictate the camera scale.
              coverage: CONNECTED_NETWORK_FRAME_COVERAGE,
              paddingRatio: CONNECTED_NETWORK_FRAME_PADDING,
            }
          : {};
        helios.frameNetwork({ ...connectedFrameOptions, animate: false });
        if (connectedFrameNodeIndexes.length) {
          // Follow the layout centroid while it settles, but retain the
          // distance selected by frameNetwork so refreshes cannot zoom.
          helios.cameraFollowNodes(
            connectedFrameNodeIndexes,
            { animate: true, durationMs: 400, zoomScale: 1 },
          );
        }
        frameTimer = window.setTimeout(
          () => {
            if (heliosRef.current === helios) {
              helios.frameNetwork({ ...connectedFrameOptions, animate: true });
            }
          },
          1800,
        );
        heliosRef.current = helios;
        graphRef.current = { ...graph, edges: visibleEdges };
        setReady(true);
      } catch (error) {
        disposeGraph();
        if (!cancelled) setRenderError(error.message || "Helios could not render this graph.");
      }
    }

    mountGraph();
    return () => {
      cancelled = true;
      if (latestGraphRef.current !== graph) return;
      if (frameTimer) window.clearTimeout(frameTimer);
      if (heliosRef.current === helios) heliosRef.current = null;
      disposeGraph();
    };
  }, [graph, onSelectionChange]);

  function updateLinkDistance(event) {
    const value = Number(event.target.value);
    linkDistanceRef.current = value;
    setLinkDistance(value);
    const helios = heliosRef.current;
    helios?.behavior.layout.parameter("linkDistance", value);
    helios?.behavior.layout.reheat("dashboard-spacing");
  }

  function updateNodeSize(event) {
    const value = Number(event.target.value);
    nodeSizeScaleRef.current = value;
    setNodeSizeScale(value);
    heliosRef.current?.behavior.appearance.appearance({ nodeSizeScale: value });
  }

  function updateEdgeWidth(event) {
    const value = Number(event.target.value);
    edgeWidthScaleRef.current = value;
    setEdgeWidthScale(value);
    heliosRef.current?.behavior.appearance.appearance({ edgeWidthScale: value });
  }

  function zoomNetwork(direction) {
    const helios = heliosRef.current;
    const pose = helios?.cameraPose?.();
    if (!pose) return;

    const scale = direction === "in" ? CAMERA_ZOOM_FACTOR : 1 / CAMERA_ZOOM_FACTOR;
    const nextPose = pose.mode === "3d"
      ? { distance: pose.distance / scale }
      : { zoom: pose.zoom * scale };
    helios.setCameraPose(nextPose, {
      source: "ui",
      manual: true,
      reason: `dashboard-zoom-${direction}`,
    });
  }

  function highlightLegendCategory(kind, type) {
    const helios = heliosRef.current;
    const ids = legendIndexesRef.current[kind]?.get(type) || [];
    if (!helios) return;
    if (!ids.length) {
      helios._clearHighlightSource?.("dashboard:legend-hover");
      return;
    }
    helios._setHighlightSource?.(
      "dashboard:legend-hover",
      kind === "nodes" ? { nodes: ids } : { edges: ids },
    );
  }

  function clearLegendHover() {
    heliosRef.current?._clearHighlightSource?.("dashboard:legend-hover");
  }

  function edgeIsVisible(edge) {
    return Boolean(
      edge
      && !hiddenEdgeTypesRef.current.has(edge.actionType)
      && !hiddenNodeTypesRef.current.has(nodeTypesByIdRef.current.get(edge.source))
      && !hiddenNodeTypesRef.current.has(nodeTypesByIdRef.current.get(edge.target)),
    );
  }

  function toggleNodeType(type) {
    const next = hiddenNodeTypes.includes(type)
      ? hiddenNodeTypes.filter((entry) => entry !== type)
      : [...hiddenNodeTypes, type];
    const hiddenTypes = new Set(next);
    hiddenNodeTypesRef.current = hiddenTypes;
    setHiddenNodeTypes(next);
    applyNetworkFilters(hiddenTypes, hiddenEdgeTypesRef.current);
  }

  function toggleEdgeType(type) {
    const next = hiddenEdgeTypes.includes(type)
      ? hiddenEdgeTypes.filter((entry) => entry !== type)
      : [...hiddenEdgeTypes, type];
    const hiddenTypes = new Set(next);
    hiddenEdgeTypesRef.current = hiddenTypes;
    setHiddenEdgeTypes(next);
    applyNetworkFilters(hiddenNodeTypesRef.current, hiddenTypes);
  }

  function applyNetworkFilters(hiddenUserTypes, hiddenActionTypes) {
    const helios = heliosRef.current;
    const network = networkRef.current;
    const currentGraph = graphRef.current;
    helios?._clearHighlightSource?.("dashboard:legend-hover");
    helios?.getBehavior("hover")?.update({
      otherHighlightNodeStyle: unhighlightedNodeStyle(1),
    });
    helios?.getBehavior("selection")?.clearSelection();
    helios?.getBehavior("hover")?.clearNodeHover({ silent: true, force: true });
    helios?.getBehavior("hover")?.clearEdgeHover({ silent: true, force: true });
    hoveredEdgeIndexRef.current = null;
    onSelectionChange?.(null);
    if (!helios || !network || !currentGraph) return;
    writeFilterAttributes(
      network,
      currentGraph.nodes,
      currentGraph.edges,
      nodeIndexesRef.current,
      edgeIndexesRef.current,
      hiddenUserTypes,
      hiddenActionTypes,
    );
    configureVisibilityMappers(helios, currentGraph.nodes, userTypeOrder);
    filteredNodeIndexesRef.current = updateFilteredNodeStates(
      helios,
      currentGraph.nodes,
      currentGraph.edges,
      nodeIndexesRef.current,
      hiddenUserTypes,
      hiddenActionTypes,
      filteredNodeIndexesRef.current,
    );
  }

  const userTypes = orderedUserTypes(
    graph.nodes.map((node) => node.userType),
    userTypeOrder,
  );
  const userTypeColors = networkUserColors(userTypes, userTypeOrder);
  const actionTypes = [...new Set(graph.edges.map((edge) => edge.actionType))];

  function toggleLegend() {
    if (showLegend) clearLegendHover();
    setShowLegend((current) => !current);
  }

  return (
    <div className="network-stage">
      <div ref={containerRef} className="helios-container" />
      {!ready && !renderError && <div className="network-overlay">Preparing Helios renderer…</div>}
      {renderError && <div className="network-overlay network-error">{renderError}</div>}
      {ready && (
        <>
          {showLegend && <div id="network-frame-legend" className="network-frame-legend">
            <FilterGroup
              title="User type"
              types={userTypes}
              colors={userTypeColors}
              fallback="#56b4e9"
              hiddenTypes={hiddenNodeTypes}
              onEnter={(type) => highlightLegendCategory("nodes", type)}
              onLeave={clearLegendHover}
              onToggle={toggleNodeType}
              toggleable={userTypes.length > 1}
              formatLabel={formatUserType}
            />
            <FilterGroup
              title="Interaction type"
              types={actionTypes}
              colors={NETWORK_ACTION_COLORS}
              fallback="#b7c4ce"
              hiddenTypes={hiddenEdgeTypes}
              onEnter={(type) => highlightLegendCategory("edges", type)}
              onLeave={clearLegendHover}
              onToggle={toggleEdgeType}
            />
          </div>}
          {showControls && <div id="network-parameter-controls" className="network-controls">
            <label>
              <span>Link distance</span>
              <input
                type="range"
                min="1"
                max="50"
                step="1"
                value={linkDistance}
                onChange={updateLinkDistance}
              />
              <output>{linkDistance.toFixed(0)}</output>
            </label>
            <label>
              <span>Node size</span>
              <input
                type="range"
                min="0.5"
                max="3"
                step="0.05"
                value={nodeSizeScale}
                onChange={updateNodeSize}
              />
              <output>{nodeSizeScale.toFixed(2)}</output>
            </label>
            <label>
              <span>Edge thickness</span>
              <input
                type="range"
                min="0.05"
                max="1"
                step="0.05"
                value={edgeWidthScale}
                onChange={updateEdgeWidth}
              />
              <output>{edgeWidthScale.toFixed(2)}</output>
            </label>
          </div>}
          <div className="network-display-toggles" aria-label="Network display options">
            <button
              type="button"
              className={showLegend ? "is-active" : ""}
              aria-pressed={showLegend}
              aria-controls="network-frame-legend"
              title={showLegend ? "Hide legend" : "Show legend"}
              onClick={toggleLegend}
            >
              Legend
            </button>
            <button
              type="button"
              className={showControls ? "is-active" : ""}
              aria-pressed={showControls}
              aria-controls="network-parameter-controls"
              title={showControls ? "Hide controls" : "Show controls"}
              onClick={() => setShowControls((current) => !current)}
            >
              Controls
            </button>
          </div>
          <div className="network-zoom-controls" aria-label="Network zoom controls">
            <button
              type="button"
              aria-label="Zoom in"
              title="Zoom in"
              onClick={() => zoomNetwork("in")}
            >
              +
            </button>
            <button
              type="button"
              aria-label="Zoom out"
              title="Zoom out"
              onClick={() => zoomNetwork("out")}
            >
              −
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function connectedNodeIndexes(edges, nodeIndexes) {
  const connected = new Set();
  edges.forEach((edge) => {
    const sourceIndex = nodeIndexes.get(edge.source);
    const targetIndex = nodeIndexes.get(edge.target);
    if (sourceIndex !== undefined) connected.add(sourceIndex);
    if (targetIndex !== undefined) connected.add(targetIndex);
  });
  return [...connected];
}

function FilterGroup({
  title,
  types,
  colors,
  fallback,
  hiddenTypes,
  onEnter,
  onLeave,
  onToggle,
  toggleable = true,
  formatLabel = (type) => type,
}) {
  return (
    <div className="network-frame-legend-group">
      <strong>{title}</strong>
      {types.map((type) => {
        const visible = !hiddenTypes.includes(type);
        const color = colors[type] || fallback;
        const label = formatLabel(type);
        if (!toggleable) {
          return (
            <div
              key={type}
              className="network-type-filter is-static"
              onPointerEnter={() => onEnter(type)}
              onPointerLeave={onLeave}
            >
              <i style={{ background: color }} />
              <span>{label}</span>
            </div>
          );
        }
        return (
          <label
            key={type}
            className={`network-type-filter${visible ? "" : " is-filtered"}`}
            title={visible ? `Uncheck to filter ${label}` : `Check to show ${label}`}
            onPointerDown={(event) => event.stopPropagation()}
            onPointerUp={(event) => event.stopPropagation()}
            onWheel={(event) => event.stopPropagation()}
            onPointerEnter={() => { if (visible) onEnter(type); }}
            onPointerLeave={onLeave}
          >
            <input
              type="checkbox"
              checked={visible}
              onChange={() => onToggle(type)}
              onClick={(event) => event.stopPropagation()}
            />
            <i style={{ background: color }} />
            <span>{label}</span>
          </label>
        );
      })}
    </div>
  );
}

function groupIndexes(items, indexes, attribute, count) {
  const groups = new Map();
  items.forEach((item, position) => {
    const type = item[attribute];
    const index = Number(indexes[position]);
    if (!Number.isInteger(index) || index < 0 || (Number.isInteger(count) && index >= count)) return;
    const group = groups.get(type) || [];
    group.push(index);
    groups.set(type, group);
  });
  return groups;
}

function writeGraphAttributes(
  network,
  nodes,
  edges,
  nodeIndexes,
  edgeIndexes,
  hiddenNodeTypes = new Set(),
  hiddenEdgeTypes = new Set(),
) {
  const nodesByIndex = itemsByNetworkIndex(nodes, nodeIndexes);
  const edgesByIndex = itemsByNetworkIndex(edges, edgeIndexes);

  network.nodeAttribute("label", (current, index) => nodesByIndex.get(index)?.label ?? current ?? "");
  network.nodeAttribute("userId", (current, index) => nodesByIndex.get(index)?.id ?? current ?? 0);
  network.nodeAttribute("userType", (current, index) => nodesByIndex.get(index)?.userType ?? current ?? "unknown");
  network.nodeAttribute(
    "userTypeCode",
    (current, index) => {
      const node = nodesByIndex.get(index);
      return node ? userTypeCode(node.userType) : current ?? -1;
    },
  );
  network.nodeAttribute(
    "degreeSize",
    (current, index) => {
      const degree = Math.max(0, finiteNumber(nodesByIndex.get(index)?.weightedDegree, 0));
      return Math.log1p(degree);
    },
  );
  network.nodeAttribute(
    "quality",
    (current, index) => finiteNumber(nodesByIndex.get(index)?.quality, current),
  );
  writeFilterAttributes(
    network,
    nodes,
    edges,
    nodeIndexes,
    edgeIndexes,
    hiddenNodeTypes,
    hiddenEdgeTypes,
  );

  if (!edges.length) return;
  network.edgeAttribute("label", (current, index) => {
    const edge = edgesByIndex.get(index);
    return edge ? edgeLabel(edge) : current ?? "";
  });
  network.edgeAttribute("actionId", (current, index) => edgesByIndex.get(index)?.id ?? current ?? 0);
  network.edgeAttribute(
    "actionType",
    (current, index) => edgesByIndex.get(index)?.actionType ?? current ?? "unknown",
  );
  network.edgeAttribute(
    "actionTypeCode",
    (current, index) => {
      const edge = edgesByIndex.get(index);
      return edge ? ACTION_TYPE_CODES[edge.actionType] ?? -1 : current ?? -1;
    },
  );
  network.edgeAttribute(
    "interactionCountSize",
    (current, index) => {
      const count = Math.max(1, finiteNumber(edgesByIndex.get(index)?.interactionCount, 1));
      return Math.log(count);
    },
  );
}

function configureMeasureMappers(helios, nodes, edges) {
  const maxDegreeLog = nodes.reduce(
    (maximum, node) => Math.max(
      maximum,
      Math.log1p(Math.max(0, finiteNumber(node.weightedDegree, 0))),
    ),
    0,
  );
  helios.behavior.mappers.setChannelConfig("node", "size", {
    type: "linear",
    attributes: "degreeSize",
    domain: [0, maxDegreeLog || 1],
    range: NODE_SIZE_RANGE,
    defaultValue: NODE_SIZE_RANGE[0],
  });

  if (!edges.length) return;
  const maxCountLog = edges.reduce(
    (maximum, edge) => Math.max(
      maximum,
      Math.log(Math.max(1, finiteNumber(edge.interactionCount, 1))),
    ),
    1,
  );
  helios.behavior.mappers.setChannelConfig("edge", "width", {
    type: "linear",
    attributes: "interactionCountSize",
    domain: [0, maxCountLog],
    range: EDGE_WIDTH_RANGE,
    defaultValue: EDGE_WIDTH_RANGE[0],
  });
}

function writeFilterAttributes(
  network,
  nodes,
  edges,
  nodeIndexes,
  edgeIndexes,
  hiddenNodeTypes,
  hiddenEdgeTypes,
) {
  const hiddenUsers = hiddenNodeTypes instanceof Set
    ? hiddenNodeTypes
    : new Set(hiddenNodeTypes || []);
  const hiddenTypes = hiddenEdgeTypes instanceof Set
    ? hiddenEdgeTypes
    : new Set(hiddenEdgeTypes || []);
  const nodesByIndex = itemsByNetworkIndex(nodes, nodeIndexes);
  const nodeTypesById = new Map(
    [...nodesByIndex.values()].map((node) => [node.id, node.userType]),
  );
  const edgesByIndex = itemsByNetworkIndex(edges, edgeIndexes);
  if (!edges.length) return;
  network.edgeAttribute("filterOpacity", (current, index) => {
    const edge = edgesByIndex.get(index);
    return edge && (
      hiddenTypes.has(edge.actionType)
      || hiddenUsers.has(nodeTypesById.get(edge.source))
      || hiddenUsers.has(nodeTypesById.get(edge.target))
    ) ? 0 : 1;
  });
}

function configureVisibilityMappers(helios, nodes, configuredOrder) {
  const userTypes = orderedUserTypes(
    nodes.map((node) => node.userType),
    configuredOrder,
  );
  const colors = networkUserColors(userTypes, configuredOrder);
  helios?.behavior.mappers.setChannelConfig("node", "color", {
    type: "categorical",
    attributes: "userTypeCode",
    domain: userTypes.map(userTypeCode),
    range: userTypes.map((type) => toRgbaHex(colors[type])),
    defaultValue: "#b7c4ceff",
  });
  helios?.behavior.mappers.setChannelConfig("edge", "opacity", {
    type: "linear",
    attributes: "filterOpacity",
    domain: [0, 1],
    range: [0, 1],
    defaultValue: 1,
  });
}

function updateFilteredNodeStates(
  helios,
  nodes,
  edges,
  nodeIndexes,
  hiddenNodeTypes,
  hiddenEdgeTypes,
  previousFilteredIndexes = new Set(),
) {
  const hiddenUsers = hiddenNodeTypes instanceof Set
    ? hiddenNodeTypes
    : new Set(hiddenNodeTypes || []);
  const hiddenTypes = hiddenEdgeTypes instanceof Set
    ? hiddenEdgeTypes
    : new Set(hiddenEdgeTypes || []);
  const nextFilteredIndexes = new Set();
  const nodeTypesById = new Map(nodes.map((node) => [node.id, node.userType]));

  for (const node of nodes) {
    if (!hiddenUsers.has(node.userType)) continue;
    const index = Number(nodeIndexes.get(node.id));
    if (Number.isInteger(index) && index >= 0) nextFilteredIndexes.add(index);
  }

  // Edge filtering also de-emphasizes nodes whose only connections are hidden.
  // User filtering is different: every node of a checked user type should stay
  // fully visible, even when all of its neighbors belong to a hidden type.
  if (hiddenTypes.size) {
    const connectedNodeIds = new Set();
    const visiblyConnectedNodeIds = new Set();
    for (const edge of edges) {
      connectedNodeIds.add(edge.source);
      connectedNodeIds.add(edge.target);
      if (
        !hiddenTypes.has(edge.actionType)
        && !hiddenUsers.has(nodeTypesById.get(edge.source))
        && !hiddenUsers.has(nodeTypesById.get(edge.target))
      ) {
        visiblyConnectedNodeIds.add(edge.source);
        visiblyConnectedNodeIds.add(edge.target);
      }
    }
    for (const node of nodes) {
      if (hiddenUsers.has(node.userType)) continue;
      if (connectedNodeIds.has(node.id) && !visiblyConnectedNodeIds.has(node.id)) {
        const index = Number(nodeIndexes.get(node.id));
        if (Number.isInteger(index) && index >= 0) nextFilteredIndexes.add(index);
      }
    }
  }

  const restoredIndexes = [...previousFilteredIndexes].filter(
    (index) => !nextFilteredIndexes.has(index),
  );
  const newlyFilteredIndexes = [...nextFilteredIndexes].filter(
    (index) => !previousFilteredIndexes.has(index),
  );
  if (restoredIndexes.length) {
    helios?.nodeState(restoredIndexes, "FILTERED", { mode: "remove" });
  }
  if (newlyFilteredIndexes.length) {
    helios?.nodeState(newlyFilteredIndexes, "FILTERED", { mode: "add" });
  }
  return nextFilteredIndexes;
}

function finiteNumber(value, fallback = 0) {
  const number = Number(value);
  if (Number.isFinite(number)) return number;
  const fallbackNumber = Number(fallback);
  return Number.isFinite(fallbackNumber) ? fallbackNumber : 0;
}

function itemsByNetworkIndex(items, indexes) {
  const indexed = new Map();
  for (const item of items) {
    const index = Number(indexes.get(item.id));
    if (Number.isInteger(index) && index >= 0) indexed.set(index, item);
  }
  return indexed;
}

function unhighlightedNodeStyle(opacityMul) {
  return {
    sizeMul: 1,
    opacityMul,
    outlineMul: 1,
    discard: false,
    forceMaxAlpha: false,
    colorMul: [1, 1, 1, 1],
    colorAdd: [0, 0, 0, 0],
  };
}

function edgeLabel(edge) {
  const count = Math.max(1, finiteNumber(edge.interactionCount, 1));
  return `${edge.actionType} ×${count} · User ${edge.source} → User ${edge.target}`;
}

function toRgbaHex(color) {
  return color.length === 7 ? `${color}ff` : color;
}

export default NetworkGraph;
