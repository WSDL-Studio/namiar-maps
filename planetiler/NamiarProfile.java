package namiar.tiles;

import com.onthegomap.planetiler.FeatureCollector;
import com.onthegomap.planetiler.FeatureMerge;
import com.onthegomap.planetiler.Planetiler;
import com.onthegomap.planetiler.Profile;
import com.onthegomap.planetiler.VectorTile;
import com.onthegomap.planetiler.config.Arguments;
import com.onthegomap.planetiler.geo.GeometryException;
import com.onthegomap.planetiler.reader.SourceFeature;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Element;
import org.w3c.dom.Node;

/**
 * Trial profile: one seamless tile pyramid with the schema the app's MapLibre style reads today (layers "w" and "n",
 * OSM tags as attributes), built straight from OSM data instead of a Mapsforge file per region.
 *
 * <p>Which objects go in and from which zoom comes from the same Mapsforge tag mapping the map files are written with
 * (zoom-appear, app zoom; tile zoom = app zoom - 1). Which attributes stay and which ways become polygons comes from the
 * app's theme, exactly as tools/mapa-proba/kafle.py of the app repository decides it. Not ported yet: the map reader's derived objects
 * (rock relief, massifs, steep slopes, trail bands, label thinning: mn_rock, mn_massif, mn_steep, mn_sight, mn_city).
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

  /** Named points the app reads to name a tapped place (kafle.py DATA_POINTS). */
  private static final Map<String, Set<String>> DATA_POINTS = Map.of(
    "mn_poi", Set.of("waterfall", "monument", "tower", "source"),
    "natural", Set.of("rock", "stone", "cave_entrance"),
    "tourism", Set.of("attraction", "museum"));

  NamiarProfile(Path tagMapping, Path theme) throws Exception {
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
    var profile = new NamiarProfile(Path.of(a.getString("tag_mapping", "Mapsforge tag mapping", "tag-mapping.xml")),
      Path.of(a.getString("theme", "app theme mudnav.xml", "mudnav.xml")));
    var pt = Planetiler.create(a).setProfile(profile);
    int i = 0;
    for (String src : a.getString("osm", "comma-separated OSM PBF files", "in.osm.pbf").split(",")) {
      pt.addOsmSource("osm" + (i++), Path.of(src.trim()));
    }
    pt.overwriteOutput(Path.of(a.getString("out", "output mbtiles/pmtiles", "out.mbtiles"))).run();
  }
}
