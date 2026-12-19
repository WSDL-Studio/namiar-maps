package namiar.tiles;

import com.onthegomap.planetiler.FeatureCollector;
import com.onthegomap.planetiler.FeatureMerge;
import com.onthegomap.planetiler.Planetiler;
import com.onthegomap.planetiler.Profile;
import com.onthegomap.planetiler.VectorTile;
import com.onthegomap.planetiler.config.Arguments;
import com.onthegomap.planetiler.geo.GeoUtils;
import com.onthegomap.planetiler.geo.GeometryException;
import com.onthegomap.planetiler.geo.GeometryType;
import com.onthegomap.planetiler.geo.TileCoord;
import com.onthegomap.planetiler.reader.SourceFeature;
import com.onthegomap.planetiler.reader.osm.OsmElement;
import com.onthegomap.planetiler.util.ZoomFunction;
import java.io.File;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.DoubleUnaryOperator;
import javax.xml.parsers.DocumentBuilderFactory;
import org.locationtech.jts.geom.Coordinate;
import org.locationtech.jts.geom.Envelope;
import org.locationtech.jts.geom.Geometry;
import org.locationtech.jts.geom.GeometryFactory;
import org.locationtech.jts.geom.LineString;
import org.locationtech.jts.geom.Point;
import org.locationtech.jts.geom.Polygon;
import org.locationtech.jts.index.strtree.STRtree;
import org.locationtech.jts.operation.overlayng.OverlayNG;
import org.locationtech.jts.operation.overlayng.OverlayNGRobust;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import pl.mudnav.core.avalanche.HgtDem;
import pl.mudnav.core.avalanche.HgtDemJvmKt;
import pl.mudnav.core.country.CityCatalog;
import pl.mudnav.core.poi.PoiIndex;
import pl.mudnav.map.LabelRules;
import pl.mudnav.map.RockRelief;
import pl.mudnav.map.TrailOnPath;

/**
 * Trial profile: one seamless tile pyramid with the schema the app's MapLibre style reads today (layers "w" and "n",
 * OSM tags as attributes), built straight from OSM data instead of a Mapsforge file per region.
 *
 * <p>Which objects go in and from which zoom comes from the same Mapsforge tag mapping the map files are written with
 * (zoom-appear, app zoom; tile zoom = app zoom - 1). Which attributes stay and which ways become polygons comes from the
 * app's theme, exactly as tools/mapa-proba/kafle.py of the app repository decides it.
 *
 * <p>Rock relief comes from the app's map-reader module (the same code that draws it on the old map): cliffs, crags and
 * boulders as lit facets (mn_rock) per tile zoom, and with --dem the massifs on bare rock (mn_massif, mn_steep) per
 * output tile. Run with map-reader's tool jars on the classpath (./gradlew :map-reader:toolJars in the app repository).
 *
 * <p>Which name the map shows where two would collide comes from map-reader's LabelRules, as on the old map: ranked
 * cities (mn_city, --cities), place names and map names next to the app's markers, sights above a marker (mn_sight,
 * --pois with the app's object database) and ridges named like a peak on them. Trails follow map-reader's TrailOnPath:
 * on a way with several trails the main colour runs on the way and the others beside it, and from app zoom 15 a trail
 * on its own gets back the path's points its line was simplified away from.
 */
public final class NamiarProfile implements Profile {

  /** key -> value -> app zoom from which a point / a way is in the map file; value "*" = any value. */
  private final Map<String, Map<String, Integer>> poiZoom = new HashMap<>();
  private final Map<String, Map<String, Integer>> wayZoom = new HashMap<>();
  /** Theme keys: value set, or null for any value. */
  private final Map<String, Set<String>> used = new HashMap<>();
  private final Map<String, Set<String>> area = new HashMap<>();
  private final Set<String> text = new HashSet<>();
  private final int defaultZoom;
  /** Deepest tile zoom of the output. */
  private final int maxZoom;
  /**
   * App zoom drawn on the deepest tile level. A mountain range ends at tile level 15 with the objects of app zoom 17:
   * the massif mesh gets finer with the zoom, and MapLibre enlarges that level for 16-18 (tools/mapa-proba/buduj.sh,
   * DEEP=1). Every other level shows app zoom = tile zoom + 1.
   */
  private final int deepestAppZoom;
  /** Terrain heights for the massifs; null = no massifs. */
  private final HgtDem dem;

  private static final RockRelief RELIEF = RockRelief.INSTANCE;
  private static final GeometryFactory GF = new GeometryFactory();
  /** Tile pixels (of 256) kept around a massif tile, as the other features of layer "w" keep theirs. */
  private static final double MASSIF_BUFFER_PX = 8;
  /** Source name of the sea file, the tag of a depth line in it and the app zoom from which the theme drops those lines. */
  private static final String SEA = "sea";
  private static final String SEA_LINE = "mn_sea_line";
  private static final int SEA_LINE_BELOW_ZOOM = 15;
  /** Bare rock areas seen while reading (each: app zoom it appears from, envelope in lon/lat, rings as lat/lon pairs). */
  private record Rock(int appear, Envelope bounds, double[][] rings) {}
  private final List<Rock> rocks = Collections.synchronizedList(new ArrayList<>());
  private volatile STRtree rockIndex;

  /** The app's markers (object database); null = the label rules that need them are off. */
  private final PoiIndex markers;
  /** Ranked cities; null = all cities are equal. */
  private final CityCatalog cities;
  /** Named peaks by name (lat/lon), read in the first pass over the data, before any ridge is processed. */
  private final Map<String, List<double[]>> peaks = new ConcurrentHashMap<>();

  /** Named points the app reads to name a tapped place (kafle.py DATA_POINTS). */
  private static final Map<String, Set<String>> DATA_POINTS = Map.of(
    "mn_poi", Set.of("waterfall", "monument", "tower", "source"),
    "natural", Set.of("rock", "stone", "cave_entrance"),
    "tourism", Set.of("attraction", "museum"));

  NamiarProfile(Path tagMapping, Path theme, int maxZoom, int deepestAppZoom, Path demDir, Path pois, Path cityList)
    throws Exception {
    this.maxZoom = maxZoom;
    this.deepestAppZoom = deepestAppZoom;
    markers = pois == null ? null : LabelRules.INSTANCE.readMarkers(pois.toFile());
    cities = cityList == null ? null : LabelRules.INSTANCE.readCities(cityList.toFile());
    if (demDir == null) {
      dem = null;
    } else {
      File[] hgt = demDir.toFile().listFiles((d, n) -> n.toLowerCase().endsWith(".hgt"));
      if (hgt == null || hgt.length == 0) throw new IllegalArgumentException("no .hgt files in " + demDir);
      Arrays.sort(hgt);
      dem = HgtDemJvmKt.hgtDemOf(Arrays.asList(hgt));
    }
    var f = DocumentBuilderFactory.newInstance();
    f.setNamespaceAware(false);
    var tm = f.newDocumentBuilder().parse(tagMapping.toFile()).getDocumentElement();
    defaultZoom = Integer.parseInt(tm.getAttribute("default-zoom-appear").isEmpty() ? "16" : tm.getAttribute("default-zoom-appear"));
    var tags = tm.getElementsByTagName("osm-tag");
    for (int i = 0; i < tags.getLength(); i++) {
      var t = (Element) tags.item(i);
      if ("false".equals(t.getAttribute("renderable"))) continue;
      String parent = ((Element) t.getParentNode()).getTagName();
      var target = parent.equals("pois") ? poiZoom : wayZoom;
      String v = t.getAttribute("value");
      if (v.startsWith("%")) v = "*";
      int z = t.getAttribute("zoom-appear").isEmpty() ? defaultZoom : Integer.parseInt(t.getAttribute("zoom-appear"));
      target.computeIfAbsent(t.getAttribute("key"), k -> new HashMap<>()).merge(v, z, Math::min);
      for (String eq : t.getAttribute("equivalent-values").split(",")) {
        if (!eq.isBlank()) target.get(t.getAttribute("key")).merge(eq.trim(), z, Math::min);
      }
    }
    var th = f.newDocumentBuilder().parse(theme.toFile()).getDocumentElement();
    walk(th);
  }

  private void walk(Element el) {
    for (Node c = el.getFirstChild(); c != null; c = c.getNextSibling()) {
      if (!(c instanceof Element r) || !r.getTagName().equals("rule")) continue;
      add(used, r.getAttribute("k"), r.getAttribute("v"));
      boolean hasArea = false;
      for (Node d = r.getFirstChild(); d != null; d = d.getNextSibling()) {
        if (!(d instanceof Element e)) continue;
        if (e.getTagName().equals("area")) hasArea = true;
        if (e.getTagName().equals("caption") || e.getTagName().equals("pathText")) text.add(e.getAttribute("k"));
      }
      if (hasArea && "way".equals(r.getAttribute("e"))) add(area, r.getAttribute("k"), r.getAttribute("v"));
      walk(r);
    }
  }

  private static void add(Map<String, Set<String>> d, String k, String v) {
    for (String key : k.split("\\|")) {
      if (v.equals("*")) { d.put(key, null); continue; }
      if (d.containsKey(key) && d.get(key) == null) continue;
      d.computeIfAbsent(key, x -> new HashSet<>()).addAll(List.of(v.split("\\|")));
    }
  }

  private static boolean match(Map<String, Set<String>> d, Map<String, Object> tags) {
    for (var e : tags.entrySet()) {
      if (!d.containsKey(e.getKey())) continue;
      var vs = d.get(e.getKey());
      if (vs == null || vs.contains(String.valueOf(e.getValue()))) return true;
    }
    return false;
  }

  /** App zoom from which the element is in a map file, or -1 when the tag mapping leaves it out. */
  private static int zoomOf(Map<String, Map<String, Integer>> mapping, Map<String, Object> tags) {
    int z = Integer.MAX_VALUE;
    for (var e : tags.entrySet()) {
      var vs = mapping.get(e.getKey());
      if (vs == null) continue;
      Integer v = vs.get(String.valueOf(e.getValue()));
      if (v == null) v = vs.get("*");
      if (v != null) z = Math.min(z, v);
    }
    return z == Integer.MAX_VALUE ? -1 : z;
  }

  private Map<String, Object> attrs(Map<String, Object> tags) {
    var out = new HashMap<String, Object>();
    for (var e : tags.entrySet()) {
      if (used.containsKey(e.getKey()) || text.contains(e.getKey())) out.put(e.getKey(), e.getValue());
    }
    return out;
  }

  @Override
  public void processFeature(SourceFeature sf, FeatureCollector features) {
    if (SEA.equals(sf.getSource())) {
      sea(sf, features);
      return;
    }
    try {
      relief(sf, features);
    } catch (GeometryException e) {
      e.log("rock relief of " + sf);
    }
    var tags = sf.tags();
    if (sf.isPoint()) {
      int appear = zoomOf(poiZoom, tags);
      if (appear < 0) return;
      Point at;
      try {
        at = (Point) sf.latLonGeometry();
      } catch (GeometryException e) {
        e.log("point " + sf);
        return;
      }
      var labels = new PointLabels(tags, at.getY(), at.getX());
      @SuppressWarnings("unchecked")
      Map<String, Object>[] byTile = new Map[maxZoom + 1];
      for (int t = 0; t <= maxZoom; t++) {
        int app = appZoom(t);
        if (app < appear) continue;
        var shown = labels.tagsAt(app);
        if (shown != null) byTile[t] = pointAttrs(shown);
      }
      emitPoints(features, byTile);
      return;
    }
    int appear = zoomOf(wayZoom, tags);
    int first = firstTile(appear);
    if (appear < 0 || first < 0 || !match(used, tags)) return;
    var a = attrs(tags);
    boolean isArea = match(area, tags) && sf.canBePolygon();
    if (!isArea && !sf.canBeLine()) return;
    Object name = a.get("name");
    if (name != null) {
      int lastNamed = lastNamedTile(sf, tags, name.toString());
      if (lastNamed < first) a.remove("name");
      else if (lastNamed < maxZoom) a.put("name", ZoomFunction.maxZoom(lastNamed, name));
    }
    for (var shown : trailLanes(a)) {
      var f = isArea ? features.polygon("w") : features.line("w");
      f.setZoomRange(first, maxZoom).setBufferPixels(16).setMinPixelSize(isArea ? 1 : 0.5).setPixelTolerance(0.25);
      shown.forEach(f::setAttr);
    }
  }

  // --- The sea (OSM has only the coastline) ---

  /**
   * The sea, its steps of depth and their lines from the file of the app repo's tools/mapa-proba/sea.py --geojson:
   * each object carries its one tag as a property and goes to layer "w" as the same generator's tiles have it today.
   * The lines stop where the theme stops drawing them.
   */
  private void sea(SourceFeature sf, FeatureCollector features) {
    boolean line = sf.tags().containsKey(SEA_LINE);
    int last = line ? lastTileBefore(SEA_LINE_BELOW_ZOOM) : maxZoom;
    if (last < 0 || (line ? !sf.canBeLine() : !sf.canBePolygon())) return;
    var f = line ? features.line("w") : features.polygon("w");
    f.setZoomRange(0, last).setBufferPixels(16).setMinPixelSize(line ? 0.5 : 1).setPixelTolerance(0.25);
    sf.tags().forEach(f::setAttr);
  }

  // --- Trails on their ways (map-reader's TrailOnPath, as on the old map) ---

  /** A way with several trail colours as two lines (the others beside the main one, the main one on the way). */
  private static List<Map<String, Object>> trailLanes(Map<String, Object> attrs) {
    int trails = 0;
    for (String k : attrs.keySet()) if (k.startsWith("trail_")) trails++;
    if (trails < 2) return List.of(attrs);
    var plain = new LinkedHashMap<String, String>();
    for (var e : attrs.entrySet()) if (e.getValue() instanceof String v) plain.put(e.getKey(), v);
    var lanes = TrailOnPath.INSTANCE.laneTags(plain);
    if (lanes == null) return List.of(attrs);
    List<Map<String, Object>> out = new ArrayList<>();
    for (var lane : lanes) {
      var m = new HashMap<String, Object>(attrs);
      m.keySet().removeIf(k -> k.startsWith("trail_"));
      lane.forEach((k, v) -> { if (k.startsWith("trail_")) m.put(k, v); });
      out.add(m);
    }
    return out;
  }

  /** Same point of two lines of one tile: decoded tile coordinates are exact multiples of 1/4096 px or coarser. */
  private static long tileKey(double x, double y) {
    return Math.round(x * 4096) << 32 | (Math.round(y * 4096) & 0xffffffffL);
  }

  /** The parts of a line feature as x, y pairs (tile pixels). */
  private static List<double[]> lineParts(VectorTile.Feature f) throws GeometryException {
    Geometry g = f.geometry().decode();
    List<double[]> out = new ArrayList<>();
    for (int i = 0; i < g.getNumGeometries(); i++) {
      Coordinate[] c = g.getGeometryN(i).getCoordinates();
      double[] xy = new double[c.length * 2];
      for (int j = 0; j < c.length; j++) { xy[2 * j] = c[j].x; xy[2 * j + 1] = c[j].y; }
      out.add(xy);
    }
    return out;
  }

  /** Trails on their own in layer "w" with the path's points back (TrailOnPath.restore on the old map). */
  private static Map<String, List<VectorTile.Feature>> trailsOnPaths(Map<String, List<VectorTile.Feature>> layers) {
    var w = layers.get("w");
    if (w == null || w.stream().noneMatch(f -> TrailOnPath.INSTANCE.isCentredTrail(f.tags()))) return layers;
    List<double[]> paths = new ArrayList<>();
    for (var f : w) {
      if (!f.tags().containsKey("highway") || f.geometry().geomType() != GeometryType.LINE) continue;
      try {
        paths.addAll(lineParts(f));
      } catch (GeometryException e) {
        e.log("path in a tile");
      }
    }
    if (paths.isEmpty()) return layers;
    var points = new TrailOnPath.PathPoints(paths, NamiarProfile::tileKey);
    var out = new ArrayList<VectorTile.Feature>(w.size());
    boolean changed = false;
    for (var f : w) {
      if (f.geometry().geomType() != GeometryType.LINE || !TrailOnPath.INSTANCE.isCentredTrail(f.tags())) { out.add(f); continue; }
      try {
        var parts = lineParts(f);
        boolean restored = false;
        LineString[] lines = new LineString[parts.size()];
        for (int i = 0; i < parts.size(); i++) {
          double[] xy = points.restore(parts.get(i));
          if (xy != null) restored = true; else xy = parts.get(i);
          Coordinate[] c = new Coordinate[xy.length / 2];
          for (int j = 0; j < c.length; j++) c[j] = new Coordinate(xy[2 * j], xy[2 * j + 1]);
          lines[i] = GF.createLineString(c);
        }
        if (!restored) { out.add(f); continue; }
        Geometry g = lines.length == 1 ? lines[0] : GF.createMultiLineString(lines);
        out.add(f.copyWithNewGeometry(VectorTile.encodeGeometry(g, f.geometry().scale())));
        changed = true;
      } catch (GeometryException e) {
        e.log("trail in a tile");
        out.add(f);
      }
    }
    if (!changed) return layers;
    var result = new HashMap<>(layers);
    result.put("w", out);
    return result;
  }

  // --- Label rules (map-reader's LabelRules, as LabelOnceMapFile applies them on the old map) ---

  @Override
  public void preprocessOsmNode(OsmElement.Node node) {
    var t = node.tags();
    Object name = t.get("name");
    if (name != null && "peak".equals(t.get("natural"))) {
      peaks.computeIfAbsent(name.toString(), k -> Collections.synchronizedList(new ArrayList<>()))
        .add(new double[] {node.lat(), node.lon()});
    }
  }

  /** The first tile zoom that shows an object of app zoom [appear], or -1 when even the deepest one does not. */
  private int firstTile(int appear) {
    for (int t = 0; t <= maxZoom; t++) if (appZoom(t) >= appear) return t;
    return -1;
  }

  /**
   * The last tile zoom on which a way keeps its name: a ridge named like a peak on it never does, a building or a
   * named rock with a marker of the same name next to it loses its name where the marker shows it.
   */
  private int lastNamedTile(SourceFeature sf, Map<String, Object> tags, String name) {
    try {
      if (tags.entrySet().stream().anyMatch(e -> LabelRules.INSTANCE.isRidge(e.getKey(), String.valueOf(e.getValue())))) {
        var onIt = peaks.get(name);
        if (onIt != null) {
          double[] line = latLon(sf.latLonGeometry().getCoordinates());
          synchronized (onIt) {
            for (double[] p : onIt) if (LabelRules.INSTANCE.peakOnLine(p[0], p[1], line)) return -1;
          }
        }
      }
      if (markers != null && tags.entrySet().stream().anyMatch(e -> LabelRules.INSTANCE.areaDrawnByMarker(e.getKey(), String.valueOf(e.getValue())))) {
        // The old map reads the way's first ring: the outline of a building, the line of an unclosed way.
        Geometry first = sf.latLonGeometry().getGeometryN(0);
        Coordinate[] ring = first instanceof Polygon poly ? poly.getExteriorRing().getCoordinates() : first.getCoordinates();
        if (ring.length > 0) {
          double lat = 0, lon = 0;
          for (Coordinate c : ring) { lat += c.y; lon += c.x; }
          Double from = LabelRules.INSTANCE.sameNameMarkerFrom(markers, lat / ring.length, lon / ring.length, name);
          if (from != null) return lastTileBefore((int) Math.ceil(from));
        }
      }
    } catch (GeometryException e) {
      e.log("label rules of " + sf);
    }
    return maxZoom;
  }

  /** The last tile zoom whose app zoom is below [appZoom] (-1: none). */
  private int lastTileBefore(int appZoom) {
    int last = -1;
    for (int t = 0; t <= maxZoom; t++) if (appZoom(t) < appZoom) last = t;
    return last;
  }

  /** The label rules of one point: what it shows on each app zoom (lookups in the markers and cities done once). */
  private final class PointLabels {
    private final Map<String, Object> tags;
    private final String name;
    private final double lat;
    private final double lon;
    private final String cityRank;
    private final boolean plainCity;
    private final boolean locality;
    private final boolean markerNear;
    private final int nameGoesFrom;
    private final String sightKey;

    PointLabels(Map<String, Object> tags, double lat, double lon) {
      this.tags = tags;
      this.lat = lat;
      this.lon = lon;
      Object n = tags.get("name");
      name = n == null ? null : n.toString();
      boolean city = name != null && "city".equals(tags.get("place"));
      cityRank = city && cities != null ? LabelRules.INSTANCE.cityRank(cities, name, lat, lon) : null;
      plainCity = city && cities != null && cityRank == null;
      locality = has(LabelRules.INSTANCE::isLocality);
      String sight = null;
      for (var e : tags.entrySet()) if (LabelRules.INSTANCE.isSight(e.getKey(), String.valueOf(e.getValue()))) { sight = e.getKey(); break; }
      sightKey = name == null ? null : sight;
      markerNear = markers != null && (locality || sightKey != null) && LabelRules.INSTANCE.markerLabelNear(markers, lat, lon);
      Double from = markers != null && name != null && has(LabelRules.INSTANCE::drawnByMarker)
        ? LabelRules.INSTANCE.sameNameMarkerFrom(markers, lat, lon, name) : null;
      nameGoesFrom = from == null ? Integer.MAX_VALUE : (int) Math.ceil(from);
    }

    private boolean has(java.util.function.BiPredicate<String, String> rule) {
      for (var e : tags.entrySet()) if (rule.test(e.getKey(), String.valueOf(e.getValue()))) return true;
      return false;
    }

    /** The tags the point shows on app zoom [app], or null when it is left out there. */
    Map<String, Object> tagsAt(int app) {
      if (plainCity && LabelRules.INSTANCE.crowdedByRankedCity(cities, name, lat, lon, app)) return null;
      if (locality && markerNear && app >= LabelRules.MARKER_LABELS_FROM_ZOOM) return null;
      boolean dropName = app >= nameGoesFrom;
      boolean sight = sightKey != null && !dropName && markerNear && app >= LabelRules.MARKER_LABELS_FROM_ZOOM;
      if (cityRank == null && !dropName && !sight) return tags;
      var out = new HashMap<>(tags);
      if (cityRank != null) {
        out.remove("place");
        out.put(LabelRules.CITY_KEY, cityRank);
      }
      if (dropName) out.remove("name");
      if (sight) out.put(LabelRules.SIGHT_KEY, out.remove(sightKey));
      return out;
    }
  }

  /** What a point carries into the tile with [tags], or null when the style draws nothing for it (kafle.py). */
  private Map<String, Object> pointAttrs(Map<String, Object> tags) {
    Map<String, Object> extra = null;
    Object name = tags.get("name");
    if (name != null) {
      for (var dp : DATA_POINTS.entrySet()) {
        Object v = tags.get(dp.getKey());
        if (v != null && dp.getValue().contains(v.toString())) { extra = Map.of(dp.getKey(), v, "name", name); break; }
      }
    }
    if (!match(used, tags) && extra == null) return null;
    var a = attrs(tags);
    if (extra != null) a.putAll(extra);
    return a;
  }

  /** One point feature per run of tile zooms that show it; attributes that change within a run vary by zoom. */
  private void emitPoints(FeatureCollector features, Map<String, Object>[] byTile) {
    int t = 0;
    while (t <= maxZoom) {
      if (byTile[t] == null) { t++; continue; }
      int from = t;
      while (t + 1 <= maxZoom && byTile[t + 1] != null) t++;
      int to = t;
      var p = features.point("n").setZoomRange(from, to).setBufferPixels(16);
      Set<String> keys = new HashSet<>();
      for (int z = from; z <= to; z++) keys.addAll(byTile[z].keySet());
      for (String key : keys) {
        Object v = byTile[from].get(key);
        boolean same = true;
        for (int z = from + 1; z <= to && same; z++) same = java.util.Objects.equals(v, byTile[z].get(key));
        if (same) p.setAttr(key, v);
        else p.setAttr(key, (ZoomFunction<Object>) z -> z >= from && z <= to ? byTile[z].get(key) : null);
      }
      t++;
    }
  }

  // --- Rock relief (map-reader's RockRelief; app zoom = tile zoom + 1) ---

  /**
   * Cliffs, crags and boulders as lit facets, from the app zoom the element is in a map file (and not before
   * RockRelief.FROM_ZOOM) down to the deepest tile zoom; bare rock areas are only remembered here, their massifs are
   * made per output tile in {@link #postProcessTileFeatures}.
   */
  private void relief(SourceFeature sf, FeatureCollector features) throws GeometryException {
    Object natural = sf.getTag("natural");
    if (natural == null) return;
    String kind = natural.toString();
    boolean point = sf.isPoint();
    int appear = zoomOf(point ? poiZoom : wayZoom, sf.tags());
    if (appear < 0) return;
    if (kind.equals("bare_rock")) {
      if (dem != null && !point && sf.canBePolygon()) remember(sf.latLonGeometry(), appear);
      return;
    }
    boolean cliff = kind.equals("cliff");
    if (!cliff && !kind.equals("rock") && !kind.equals("stone")) return;
    // The old map reads the outer ring of an area and the line of a way (RockRelief.ways).
    List<double[]> lines = new ArrayList<>();
    double[] at = null;
    if (point) {
      Point p = (Point) sf.latLonGeometry();
      at = new double[] {p.getY(), p.getX()};
    } else {
      // A way keeps its node order (the side of a cliff); a multipolygon gives its outer rings.
      Geometry g;
      if (sf.canBeLine()) g = GeoUtils.worldToLatLonCoords(sf.line());
      else if (!cliff && sf.canBePolygon()) g = sf.latLonGeometry();
      else return;
      for (int i = 0; i < g.getNumGeometries(); i++) {
        Geometry part = g.getGeometryN(i);
        if (part instanceof Polygon poly) lines.add(latLon(poly.getExteriorRing().getCoordinates()));
        else if (part instanceof LineString line) lines.add(latLon(line.getCoordinates()));
      }
    }
    for (int z = 0; z <= maxZoom; z++) {
      int app = appZoom(z);
      if (app < Math.max(RockRelief.FROM_ZOOM, appear)) continue;
      if (at != null) emitFacets(features, RELIEF.boulder(at[0], at[1], app), z);
      for (double[] line : lines) {
        if (cliff) {
          emitFacets(features, RELIEF.cliff(line, app), z);
        } else if (line.length >= 8 && line[0] == line[line.length - 2] && line[1] == line[line.length - 1]) {
          emitFacets(features, RELIEF.crag(line, app), z);
        }
      }
    }
  }

  /** App zoom whose objects a tile level shows. */
  private int appZoom(int tileZoom) {
    return tileZoom == maxZoom ? deepestAppZoom : tileZoom + 1;
  }

  /** Facets of one source object on one tile zoom: one shape per tag value (the style draws one layer per value). */
  private static void emitFacets(FeatureCollector features, List<RockRelief.Facet> facets, int zoom) {
    if (facets == null || facets.isEmpty()) return;
    Map<String, List<Geometry>> byValue = new LinkedHashMap<>();
    for (var f : facets) {
      Polygon p = polygon(f.getRing(), GeoUtils::getWorldX, GeoUtils::getWorldY);
      if (p != null) byValue.computeIfAbsent(RELIEF.facetValue(f.getShade()), v -> new ArrayList<>()).add(p);
    }
    for (var e : byValue.entrySet()) {
      Geometry g = OverlayNGRobust.union(e.getValue());
      if (g == null || g.isEmpty()) continue;
      features.geometry("w", g).setZoomRange(zoom, zoom).setBufferPixels(16).setMinPixelSize(0).setPixelTolerance(0)
        .setAttr(RockRelief.KEY, e.getKey());
    }
  }

  private void remember(Geometry lonLat, int appear) {
    for (int i = 0; i < lonLat.getNumGeometries(); i++) {
      if (!(lonLat.getGeometryN(i) instanceof Polygon poly) || poly.getExteriorRing().getNumPoints() < 4) continue;
      double[][] rings = new double[1 + poly.getNumInteriorRing()][];
      rings[0] = latLon(poly.getExteriorRing().getCoordinates());
      for (int h = 0; h < poly.getNumInteriorRing(); h++) rings[h + 1] = latLon(poly.getInteriorRingN(h).getCoordinates());
      rocks.add(new Rock(appear, poly.getEnvelopeInternal(), rings));
    }
  }

  /** The bare rock index, built once all features are read (tiles are post-processed after that). */
  private STRtree rockIndex() {
    STRtree index = rockIndex;
    if (index != null) return index;
    synchronized (rocks) {
      if (rockIndex == null) {
        var t = new STRtree();
        for (Rock r : rocks) t.insert(r.bounds(), r);
        t.build();
        rockIndex = t;
      }
      return rockIndex;
    }
  }

  /**
   * Massifs on bare rock for one output tile: map-reader computes them for the app tiles under it (two by two, four by
   * four on a deeper app zoom; the grid and its jitter are global, so neighbouring tiles join without seams), clipped
   * to the tile and its buffer.
   */
  @Override
  public Map<String, List<VectorTile.Feature>> postProcessTileFeatures(TileCoord tile, Map<String, List<VectorTile.Feature>> layers) {
    if (appZoom(tile.z()) >= TrailOnPath.FROM_ZOOM) layers = trailsOnPaths(layers);
    return massifs(tile, layers);
  }

  private Map<String, List<VectorTile.Feature>> massifs(TileCoord tile, Map<String, List<VectorTile.Feature>> layers) {
    int app = appZoom(tile.z());
    if (dem == null || app < RockRelief.MASSIF_FROM_ZOOM || rocks.isEmpty()) return layers;
    Envelope env = tile.getEnvelope();
    Envelope query = new Envelope(env);
    query.expandBy(env.getWidth() / 4, env.getHeight() / 4);
    List<double[][]> rock = new ArrayList<>();
    for (Object o : rockIndex().query(query)) {
      Rock r = (Rock) o;
      if (r.appear() <= app && r.bounds().intersects(query)) rock.add(r.rings());
    }
    if (rock.isEmpty()) return layers;
    int span = 1 << (app - tile.z());
    int[] tiles = {span * tile.x(), span * tile.y(), span * tile.x() + span - 1, span * tile.y() + span - 1};
    List<RockRelief.Shape> shapes = RELIEF.massifShapes(rock, List.of(), app, tiles, (lat, lon) -> dem.elevation(lat, lon));
    if (shapes.isEmpty()) return layers;
    double scale = Math.pow(2, tile.z());
    DoubleUnaryOperator px = lon -> (GeoUtils.getWorldX(lon) * scale - tile.x()) * 256;
    DoubleUnaryOperator py = lat -> (GeoUtils.getWorldY(lat) * scale - tile.y()) * 256;
    Geometry clip = GF.toGeometry(new Envelope(-MASSIF_BUFFER_PX, 256 + MASSIF_BUFFER_PX, -MASSIF_BUFFER_PX, 256 + MASSIF_BUFFER_PX));
    Map<String, List<Geometry>> byTag = new LinkedHashMap<>();
    for (var s : shapes) {
      for (double[] ring : s.getRings()) {
        Polygon p = polygon(ring, px, py);
        if (p != null) byTag.computeIfAbsent(s.getKey() + "=" + s.getValue(), k -> new ArrayList<>()).add(p);
      }
    }
    var out = new HashMap<>(layers);
    var w = new ArrayList<>(layers.getOrDefault("w", List.of()));
    for (var e : byTag.entrySet()) {
      Geometry g = OverlayNGRobust.union(e.getValue());
      if (g == null || g.isEmpty()) continue;
      g = OverlayNGRobust.overlay(g, clip, OverlayNG.INTERSECTION);
      if (g.isEmpty()) continue;
      String[] kv = e.getKey().split("=", 2);
      w.add(new VectorTile.Feature("w", 0, VectorTile.encodeGeometry(tileOrientation(g)), Map.of(kv[0], kv[1])));
    }
    out.put("w", w);
    return out;
  }

  /**
   * Rings wound as vector tiles want them (outer rings with a positive area in tile coordinates, holes negative):
   * otherwise MapLibre reads some outer rings as holes and whole patches of the massif go missing. Planetiler winds
   * the features it renders itself the same way.
   */
  private static Geometry tileOrientation(Geometry g) {
    Geometry o = g.copy();
    o.normalize();
    return o.reverse();
  }

  /** Lat/lon pairs (map-reader's order) of a lon/lat coordinate sequence. */
  private static double[] latLon(Coordinate[] c) {
    double[] out = new double[c.length * 2];
    for (int i = 0; i < c.length; i++) { out[2 * i] = c[i].y; out[2 * i + 1] = c[i].x; }
    return out;
  }

  /**
   * A closed polygon from lat/lon pairs projected by [x] (longitude) and [y] (latitude); rings that close back on
   * themselves (fewer than three distinct corners) are dropped, as kafle.py drops them.
   */
  private static Polygon polygon(double[] ring, DoubleUnaryOperator x, DoubleUnaryOperator y) {
    int n = ring.length / 2;
    if (n < 3) return null;
    boolean closed = ring[0] == ring[2 * n - 2] && ring[1] == ring[2 * n - 1];
    int m = closed ? n : n + 1;
    if (m < 4) return null;
    Coordinate[] c = new Coordinate[m];
    for (int i = 0; i < n; i++) c[i] = new Coordinate(x.applyAsDouble(ring[2 * i + 1]), y.applyAsDouble(ring[2 * i]));
    if (!closed) c[n] = new Coordinate(c[0]);
    else c[n - 1] = new Coordinate(c[0]);
    Polygon p = GF.createPolygon(c);
    if (p.isValid()) return p;
    Geometry fixed = p.buffer(0);
    return fixed instanceof Polygon q && !q.isEmpty() ? q : null;
  }

  @Override
  public List<VectorTile.Feature> postProcessLayerFeatures(String layer, int zoom, List<VectorTile.Feature> items)
    throws GeometryException {
    if (!layer.equals("w")) return items;
    // Same tags -> one shape: translucent fills are not doubled, lines and trail dashes run on without breaks
    // (kafle.py merges the same way).
    items = FeatureMerge.mergeLineStrings(items, 0, 0.25, 16);
    return FeatureMerge.mergeOverlappingPolygons(items, 0);
  }

  @Override public String name() { return "Namiar trial"; }
  @Override public String attribution() { return "© OpenStreetMap contributors"; }

  public static void main(String[] args) throws Exception {
    Arguments a = Arguments.fromArgsOrConfigFile(args);
    var pt = Planetiler.create(a);
    String dem = a.getString("dem", "folder of .hgt terrain tiles for the massifs (empty: no massifs)", "");
    String pois = a.getString("pois", "the app's object database pois.tsv.gz (empty: no marker label rules)", "");
    String cities = a.getString("cities", "the app's ranked cities cities.tsv (empty: all cities equal)", "");
    var profile = new NamiarProfile(Path.of(a.getString("tag_mapping", "Mapsforge tag mapping", "tag-mapping.xml")),
      Path.of(a.getString("theme", "app theme mudnav.xml", "mudnav.xml")), pt.config().maxzoom(),
      a.getInteger("deepest_app_zoom", "app zoom drawn on the deepest tile level (mountain ranges: 17)", pt.config().maxzoom() + 1),
      dem.isEmpty() ? null : Path.of(dem), pois.isEmpty() ? null : Path.of(pois), cities.isEmpty() ? null : Path.of(cities));
    pt.setProfile(profile);
    int i = 0;
    for (String src : a.getString("osm", "comma-separated OSM PBF files", "in.osm.pbf").split(",")) {
      if (!src.isBlank()) pt.addOsmSource("osm" + (i++), Path.of(src.trim()));
    }
    String sea = a.getString("sea", "sea, depth steps and their lines as GeoJSON (empty: no sea)", "");
    if (!sea.isEmpty()) pt.addGeoJsonSource(SEA, Path.of(sea));
    pt.overwriteOutput(Path.of(a.getString("out", "output mbtiles/pmtiles", "out.mbtiles"))).run();
  }
}
