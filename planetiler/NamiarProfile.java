package namiar.tiles;

import com.onthegomap.planetiler.FeatureCollector;
import com.onthegomap.planetiler.FeatureMerge;
import com.onthegomap.planetiler.Planetiler;
import com.onthegomap.planetiler.Profile;
import com.onthegomap.planetiler.VectorTile;
import com.onthegomap.planetiler.config.Arguments;
import com.onthegomap.planetiler.geo.GeoUtils;
import com.onthegomap.planetiler.geo.GeometryException;
import com.onthegomap.planetiler.geo.TileCoord;
import com.onthegomap.planetiler.reader.SourceFeature;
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
import pl.mudnav.map.RockRelief;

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
 * Not ported yet: trail bands, label thinning, mn_sight, mn_city.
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
  /** Bare rock areas seen while reading (each: app zoom it appears from, envelope in lon/lat, rings as lat/lon pairs). */
  private record Rock(int appear, Envelope bounds, double[][] rings) {}
  private final List<Rock> rocks = Collections.synchronizedList(new ArrayList<>());
  private volatile STRtree rockIndex;

  /** Named points the app reads to name a tapped place (kafle.py DATA_POINTS). */
  private static final Map<String, Set<String>> DATA_POINTS = Map.of(
    "mn_poi", Set.of("waterfall", "monument", "tower", "source"),
    "natural", Set.of("rock", "stone", "cave_entrance"),
    "tourism", Set.of("attraction", "museum"));

  NamiarProfile(Path tagMapping, Path theme, int maxZoom, int deepestAppZoom, Path demDir) throws Exception {
    this.maxZoom = maxZoom;
    this.deepestAppZoom = deepestAppZoom;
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
    try {
      relief(sf, features);
    } catch (GeometryException e) {
      e.log("rock relief of " + sf);
    }
    var tags = sf.tags();
    if (sf.isPoint()) {
      Map<String, Object> extra = null;
      if (sf.hasTag("name")) {
        for (var dp : DATA_POINTS.entrySet()) {
          Object v = tags.get(dp.getKey());
          if (v != null && dp.getValue().contains(v.toString())) { extra = Map.of(dp.getKey(), v, "name", tags.get("name")); break; }
        }
      }
      int z = zoomOf(poiZoom, tags);
      if (z < 0 || (!match(used, tags) && extra == null)) return;
      var a = attrs(tags);
      if (extra != null) a.putAll(extra);
      var p = features.point("n").setMinZoom(Math.max(0, z - 1)).setBufferPixels(16);
      a.forEach(p::setAttr);
      return;
    }
    int z = zoomOf(wayZoom, tags);
    if (z < 0 || !match(used, tags)) return;
    var a = attrs(tags);
    boolean isArea = match(area, tags) && sf.canBePolygon();
    var f = isArea ? features.polygon("w") : (sf.canBeLine() ? features.line("w") : null);
    if (f == null) return;
    f.setMinZoom(Math.max(0, z - 1)).setBufferPixels(16).setMinPixelSize(isArea ? 1 : 0.5).setPixelTolerance(0.25);
    a.forEach(f::setAttr);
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
    var profile = new NamiarProfile(Path.of(a.getString("tag_mapping", "Mapsforge tag mapping", "tag-mapping.xml")),
      Path.of(a.getString("theme", "app theme mudnav.xml", "mudnav.xml")), pt.config().maxzoom(),
      a.getInteger("deepest_app_zoom", "app zoom drawn on the deepest tile level (mountain ranges: 17)", pt.config().maxzoom() + 1),
      dem.isEmpty() ? null : Path.of(dem));
    pt.setProfile(profile);
    int i = 0;
    for (String src : a.getString("osm", "comma-separated OSM PBF files", "in.osm.pbf").split(",")) {
      pt.addOsmSource("osm" + (i++), Path.of(src.trim()));
    }
    pt.overwriteOutput(Path.of(a.getString("out", "output mbtiles/pmtiles", "out.mbtiles"))).run();
  }
}
