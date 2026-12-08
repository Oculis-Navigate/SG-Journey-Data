import java.io.*;
import java.nio.*;
import java.nio.file.*;
import java.util.*;
import java.security.MessageDigest;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import org.locationtech.jts.geom.*;
import org.opentripplanner.routing.graph.SerializedGraphObject;
import org.opentripplanner.street.linking.VertexLinker;
import org.opentripplanner.street.model.edge.*;
import org.opentripplanner.street.model.vertex.*;
import org.opentripplanner.street.search.TraverseMode;
import org.opentripplanner.street.search.request.StreetSearchRequest;
import org.opentripplanner.street.search.state.State;

/** Local pinned OTP 2.9.0 research export. Invoke only on a graph just built
 * from verified public inputs. This does not publish or copy transit records. */
public final class ExportOtpWalk {
    private static final StreetSearchRequest REQUEST = StreetSearchRequest.DEFAULT;
    // LINK_ONLY parents participate in endpoint snapping, NEVER full routing.
    private static final int STREET=1, NO_THRU=2, AREA=4, LINK_ONLY=16;
    private record Row(Edge edge, State base, int from, int to, int flags, int metresMM, int timeMS, double weight) {}
    private record Turn(int target, int ms, double weight) {}
    private record Point(int lat, int lon) {}
    private static int quantize(double v) {return Math.toIntExact(Math.round(v*1e8));}
    private static Point point(double lat,double lon) {return new Point(quantize(lat),quantize(lon-103));}
    private static void require(boolean condition,String reason) {if(!condition)throw new IllegalStateException(reason);}
    private static int flags(Edge edge) {
        if(edge instanceof StreetEdge street) return STREET|(street.isNoThruTraffic(TraverseMode.WALK)?NO_THRU:0)|(edge instanceof AreaEdge?AREA:0);
        return 0;
    }
    private static State walk(Edge edge,State initial) {
        State[] states=edge.traverse(initial);
        if(states.length==0)return null;
        require(states.length==1 && states[0].currentMode()==TraverseMode.WALK,"unsupported walking state transition");
        return states[0];
    }
    private static int mm(double distance) {require(Double.isFinite(distance)&&distance>=0&&distance<=100000,"distance");return (int)Math.round(distance*1000);}
    private static double weight(double w) {require(Double.isFinite(w)&&w>=-1e-5&&w<1e9,"weight");return Math.max(0,w);}
    private static final class LE implements Closeable {
        final DataOutputStream out;
        LE(Path path)throws IOException{out=new DataOutputStream(new BufferedOutputStream(Files.newOutputStream(path),1024*1024));}
        void i(int x)throws IOException{out.writeInt(Integer.reverseBytes(x));}
        void d(double x)throws IOException{out.writeLong(Long.reverseBytes(Double.doubleToLongBits(x)));}
        void p(Point p)throws IOException{i(p.lat);i(p.lon);}
        public void close()throws IOException{out.close();}
    }
    private static List<double[]> ring(LineString ring) {
        List<double[]> result=new ArrayList<>();for(var c:ring.getCoordinates())result.add(new double[]{c.y,c.x});return result;
    }
    private static List<List<List<double[]>>> polygons(Geometry geometry) {
        var result=new ArrayList<List<List<double[]>>>();
        for(int i=0;i<geometry.getNumGeometries();i++){
            var g=geometry.getGeometryN(i);require(g instanceof Polygon,"unsupported area geometry");var p=(Polygon)g;
            var rings=new ArrayList<List<double[]>>();rings.add(ring(p.getExteriorRing()));for(int j=0;j<p.getNumInteriorRing();j++)rings.add(ring(p.getInteriorRingN(j)));result.add(rings);
        }
        return result;
    }
    private static String areaKey(AreaGroup group) {
        // Parallel AreaEdges can share the same endpoints, cost and geometry
        // while referring to different polygons. Give those groups a stable
        // semantic order rather than Java object-identity hash order.
        StringBuilder key=new StringBuilder(group.getGeometry().toText());
        for(Area a:group.getAreas())key.append('|').append(a.getGeometry().toText()).append(':').append(a.getWalkSafety()).append(':').append(a.getPermission());
        group.visibilityVertices().stream().map(Vertex::getLabelString).sorted().forEach(x->key.append('|').append(x));
        return key.toString();
    }
    private static String digest(Path path)throws Exception {
        var hash=MessageDigest.getInstance("SHA-256");try(InputStream in=Files.newInputStream(path)){byte[] b=new byte[1024*1024];int n;while((n=in.read(b))!=-1)hash.update(b,0,n);}return HexFormat.of().formatHex(hash.digest());
    }
    /** Extra local linking metadata; OCOTPW03 adds link-only parent rows. */
    private static void exportLinking(Path output,Path base,List<Vertex> vertices,List<Row> rows,IdentityHashMap<Vertex,Integer> vertexIds,int maxAreaNodes)throws Exception {
        var groupIds=new IdentityHashMap<AreaGroup,Integer>();var groups=new ArrayList<AreaGroup>();
        for(Row row:rows)if(row.edge instanceof AreaEdge e&&!groupIds.containsKey(e.getArea())){groupIds.put(e.getArea(),groups.size());groups.add(e.getArea());}
        var parentIds=new IdentityHashMap<Vertex,Integer>();
        Path meta=output.resolve("otp-link-meta.bin");
        try(LE out=new LE(meta)) {
            out.out.writeBytes("OCOTPL02");out.i(vertices.size());out.i(rows.size());
            for(int i=0;i<vertices.size();i++){
                Vertex v=vertices.get(i);int flags=0;
                if(v instanceof IntersectionVertex x){flags|=1;if(x.hasDrivingTrafficLight())flags|=2;if(x.hasWalkingTrafficLight())flags|=4;}
                if(v instanceof BarrierVertex b&&!b.getBarrierPermissions().allows(TraverseMode.WALK))flags|=8;
                if(VertexLinker.getNoThruModes(v.getIncoming()).contains(TraverseMode.WALK))flags|=16;
                if(VertexLinker.getNoThruModes(v.getOutgoing()).contains(TraverseMode.WALK))flags|=32;
                // SplitterVertex overrides inferredFreeFlowing regardless of
                // degree. These are artificial vertices, not intersections.
                if(v instanceof SplitterVertex)flags|=64;
                out.i(flags);out.i(v.getDegreeIn());out.i(v.getDegreeOut());out.i(parentIds.computeIfAbsent(v.getParent(),k->parentIds.size()));out.d(v.getLat());out.d(v.getLon());
            }
            for(Row row:rows){
                if(row.edge instanceof StreetEdge e){require(!e.hasElevationExtension(),"fixed WALK area experiment requires flat exported profile");out.i(e.getInAngle());out.i(e.getOutAngle());out.d(e.calculateSpeed(REQUEST,TraverseMode.WALK,false));out.i(e instanceof AreaEdge a?groupIds.get(a.getArea()):-1);}
                else{out.i(0);out.i(0);out.d(0);out.i(-1);}
            }
        }
        var areaRows=new ArrayList<Map<String,Object>>();int omitted=0,polygonPoints=0,visibilityCount=0;
        for(AreaGroup group:groups){
            var additions=new ArrayList<Map<String,Object>>();for(Area a:group.getAreas()) additions.add(Map.of("polygons",polygons(a.getGeometry()),"walkAllowed",a.getPermission().allows(TraverseMode.WALK),"walkSafety",a.getWalkSafety()));
            var visible=new ArrayList<Map<String,Object>>();var ordered=new ArrayList<>(group.visibilityVertices());ordered.sort(Comparator.comparing(Vertex::getLabelString));
            for(Vertex v:ordered){Integer id=vertexIds.get(v);if(id==null){omitted++;continue;}var connected=new TreeSet<Integer>();for(Edge e:v.getIncoming()){Integer x=vertexIds.get(e.getFromVertex());if(x!=null)connected.add(x);}for(Edge e:v.getOutgoing()){Integer x=vertexIds.get(e.getToVertex());if(x!=null)connected.add(x);}
                visible.add(Map.of("vertex",id,"connected",connected));}
            var geometry=group.getGeometry();var c=geometry.getInteriorPoint().getCoordinate();require(c!=null,"empty area");polygonPoints+=geometry.getNumPoints();visibilityCount+=visible.size();
            areaRows.add(Map.of("polygons",polygons(geometry),"subareas",additions,"visibility",visible,"interior",new double[]{c.y,c.x},"pointCount",geometry.getNumPoints()));
        }
        var json=new ObjectMapper().enable(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS);json.writeValue(output.resolve("otp-areas.json").toFile(),Map.of("schemaVersion",2,"baseSHA256",digest(base),"metadataSHA256",digest(meta),"maxAreaNodes",maxAreaNodes,"groups",areaRows));
        System.out.println("AREA EXPORT groups="+groups.size()+" visibility="+visibilityCount+" missingVisibilityVertices="+omitted+" polygonPoints="+polygonPoints+" metaBytes="+Files.size(meta)+" jsonBytes="+Files.size(output.resolve("otp-areas.json")));
    }
    public static void main(String[] args)throws Exception {
        require(args.length==2,"graph path and owned output directory required");
        Path output=Path.of(args[1]);Files.createDirectory(output);
        var object=SerializedGraphObject.load(new File(args[0]));require(object!=null,"graph load");
        var graph=object.graph;
        // Only states directly traversable by the fixed ordinary WALK request.
        // Actual pair traversal preserves OTP turn costs, U-turn and connector
        // constraints rather than assuming every vertex join is legal.
        var permitted=new IdentityHashMap<Edge,State>();var types=new TreeMap<String,Integer>();
        Set<Vertex> vertexSet=Collections.newSetFromMap(new IdentityHashMap<>());
        var linkOnly=new ArrayList<StreetEdge>();
        for(Edge edge:graph.getEdges()) {
            State state=walk(edge,new State(edge.getFromVertex(),REQUEST));
            if(state==null){
                if(edge instanceof StreetEdge se && se.getPermission().allows(TraverseMode.WALK)){
                    // On this fixed graph the only reason such a parent is
                    // rejected is a blocked endpoint. Fail on unknown rules.
                    require(!se.canTraverse(TraverseMode.WALK) && !se.hasElevationExtension(),"unsupported link-only parent");
                    linkOnly.add(se);vertexSet.add(se.getFromVertex());vertexSet.add(se.getToVertex());
                }
                continue;
            }
            permitted.put(edge,state);vertexSet.add(edge.getFromVertex());vertexSet.add(edge.getToVertex());types.merge(edge.getClass().getSimpleName(),1,Integer::sum);
        }
        // Retain visibility-only vertices even when every original edge at
        // them was eliminated or cannot be walked. OTP can link two new
        // request vertices to the same visible boundary node.
        Set<Vertex> allGraphVertices=Collections.newSetFromMap(new IdentityHashMap<>());allGraphVertices.addAll(graph.getVertices());
        int addedVisibility=0;
        var linkable=new ArrayList<Edge>(permitted.keySet());linkable.addAll(linkOnly);
        for(Edge edge:linkable)if(edge instanceof AreaEdge e)for(Vertex v:e.getArea().visibilityVertices())if(allGraphVertices.contains(v)&&vertexSet.add(v))addedVisibility++;
        System.out.println("Visibility-only graph vertices retained="+addedVisibility);
        var vertices=new ArrayList<>(vertexSet);vertices.sort(Comparator.comparing(Vertex::getLabelString));
        var vertexIds=new IdentityHashMap<Vertex,Integer>();for(int i=0;i<vertices.size();i++)vertexIds.put(vertices.get(i),i);
        List<Row> rows=new ArrayList<>(permitted.size()+linkOnly.size());
        for(var entry:permitted.entrySet()){
            Edge e=entry.getKey();State b=entry.getValue();
            rows.add(new Row(e,b,vertexIds.get(e.getFromVertex()),vertexIds.get(e.getToVertex()),flags(e),mm(e.getDistanceMeters()),Math.toIntExact(b.getElapsedTimeMilliseconds()),weight(b.getWeight())));
        }
        for(StreetEdge e:linkOnly){
            // The pinned flat WALK formula, used only to scale legal partial
            // segments. No full-state time/weight is offered to the search.
            double length=e.getDistanceMeters(),speed=e.calculateSpeed(REQUEST,TraverseMode.WALK,false);
            double reluctance=REQUEST.walk().reluctance()*(e.isStairs()?REQUEST.walk().stairsReluctance():1);
            double safety=REQUEST.walk().safetyFactor();
            double cost=(e.getEffectiveWalkSafetyDistance()*safety+length*(1-safety))/speed*reluctance;
            rows.add(new Row(e,null,vertexIds.get(e.getFromVertex()),vertexIds.get(e.getToVertex()),flags(e)|LINK_ONLY,mm(length),0,weight(cost)));
        }
        // Stable primary order; geometry distinguishes parallel edges. Equal
        // duplicate edges can remain distinct (OTP object-identity restrictions).
        var areaKeys=new IdentityHashMap<AreaGroup,String>();
        for(Row row:rows)if(row.edge instanceof AreaEdge a)areaKeys.computeIfAbsent(a.getArea(),ExportOtpWalk::areaKey);
        rows.sort(Comparator.comparingInt(Row::from).thenComparingInt(Row::to).thenComparingInt(Row::flags).thenComparingInt(Row::metresMM).thenComparingInt(Row::timeMS).thenComparingDouble(Row::weight).thenComparing(r->r.edge.getClass().getSimpleName()).thenComparing(r->r.edge.getGeometry()==null?"":r.edge.getGeometry().toText()).thenComparing(r->r.edge instanceof AreaEdge a?areaKeys.get(a.getArea()):""));
        var ids=new IdentityHashMap<Edge,Integer>();for(int i=0;i<rows.size();i++)ids.put(rows.get(i).edge,i);
        // Separate fixed arrays avoid enormous intermediate JSON/string graphs.
        Path geometry=output.resolve("geometry.tmp"),transitions=output.resolve("turns.tmp"),edges=output.resolve("edges.tmp");
        int shapeCount=0,turnCount=0,areaCount=0,noThru=0,zeroLength=0,nonStreet=0;
        try(LE geo=new LE(geometry);LE turn=new LE(transitions);LE store=new LE(edges)) {
            for(Row row:rows) {
                Edge e=row.edge;int start=shapeCount,turnStart=turnCount;
                var line=e.getGeometry();if(line!=null){
                    var coordinates=line.getCoordinates();
                    if(e instanceof StreetEdge){
                        require(coordinates.length>=2 && coordinates[0].equals2D(e.getFromVertex().getCoordinate()) && coordinates[coordinates.length-1].equals2D(e.getToVertex().getCoordinate()),"street endpoint geometry");
                        for(int i=1;i<coordinates.length-1;i++){
                            var c=coordinates[i];require(c.x==Math.round(c.x*1e6)/1e6 && c.y==Math.round(c.y*1e6)/1e6,"unsupported intermediate geometry precision");
                        }
                    }
                    for(var coordinate:coordinates){geo.p(point(coordinate.y,coordinate.x));shapeCount++;}
                }
                if((row.flags&AREA)!=0)areaCount++;if((row.flags&NO_THRU)!=0)noThru++;if((row.flags&STREET)==0)nonStreet++;if(row.metresMM==0)zeroLength++;
                ArrayList<Turn> next=new ArrayList<>();
                if(row.base!=null)for(Edge other:e.getToVertex().getOutgoing()) {
                    Integer target=ids.get(other);if(target==null||rows.get(target).base==null)continue;State successor=walk(other,row.base);if(successor==null)continue;
                    Row destination=rows.get(target);
                    int extra=Math.toIntExact(successor.getTimeMilliseconds()-row.base.getTimeMilliseconds()-destination.timeMS);
                    double additional=successor.getWeight()-row.base.getWeight()-permitted.get(other).getWeight();
                    require(extra>=0 && additional>=-1e-5,"negative transition delta");
                    next.add(new Turn(target,extra,weight(additional)));
                }
                next.sort(Comparator.comparingInt(Turn::target));
                for(Turn t:next){turn.i(t.target);turn.i(t.ms);turn.d(t.weight);turnCount++;}
                store.i(row.from);store.i(row.to);store.i(row.metresMM);store.i(row.timeMS);store.d(row.weight);store.i(row.flags);store.i(start);store.i(shapeCount-start);store.i(turnStart);store.i(turnCount-turnStart);
            }
        }
        Path artifact=output.resolve("otp-walk.bin");
        try(LE out=new LE(artifact)) {
            out.out.writeBytes("OCOTPW03");out.i(vertices.size());out.i(rows.size());out.i(shapeCount);out.i(turnCount);
            for(Vertex v:vertices)out.p(point(v.getLat(),v.getLon()));
            Files.copy(edges,out.out);Files.copy(geometry,out.out);Files.copy(transitions,out.out);
        }
        Files.delete(edges);Files.delete(geometry);Files.delete(transitions);
        exportLinking(output,artifact,vertices,rows,vertexIds,object.buildConfig.maxAreaNodes);
        System.out.println("EXPORT vertices="+vertices.size()+" edges="+rows.size()+" shapes="+shapeCount+" transitions="+turnCount+" area="+areaCount+" noThru="+noThru+" zeroLength="+zeroLength+" nonStreet="+nonStreet+" linkOnlyParents="+linkOnly.size()+" bytes="+Files.size(artifact)+" types="+types);
    }
}
