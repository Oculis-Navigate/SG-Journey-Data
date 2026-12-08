import java.io.File;
import java.time.Instant;
import java.util.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.locationtech.jts.geom.Coordinate;
import org.opentripplanner.model.GenericLocation;
import org.opentripplanner.routing.api.request.RouteRequest;
import org.opentripplanner.routing.graph.SerializedGraphObject;
import org.opentripplanner.routing.impl.GraphPathFinder;
import org.opentripplanner.routing.linking.SameEdgeAdjuster;
import org.opentripplanner.routing.linking.internal.VertexCreationService;
import org.opentripplanner.street.linking.*;
import org.opentripplanner.street.model.StreetMode;
import org.opentripplanner.street.model.edge.*;
import org.opentripplanner.street.search.TraverseMode;

/** Local public benchmark diagnostic: distinguish generated request-time
 * area visibility edges from those existing in the same saved OTP graph.
 * Only reports aggregate edge types/lengths and case labels, not coordinates. */
public final class InspectOtpWalk {
    public static void main(String[] args)throws Exception {
        if(args.length<4)throw new IllegalArgumentException("graph.obj cases.json ISO-departure case-label ...");
        var chosen=Set.of(Arrays.copyOfRange(args,3,args.length));
        var obj=SerializedGraphObject.load(new File(args[0]));var graph=obj.graph;graph.index();
        Set<Edge> permanent=Collections.newSetFromMap(new IdentityHashMap<>());permanent.addAll(graph.getEdges());
        var service=new VertexCreationService(new VertexLinker(graph,VisibilityMode.COMPUTE_AREA_VISIBILITY_LINES,obj.buildConfig.maxAreaNodes,false));
        var cases=new ObjectMapper().readTree(new File(args[1])).get("cases");
        for(var c:cases) {
            String name=c.get("name").asText();if(!chosen.contains(name))continue;
            var a=c.get("origin");var b=c.get("destination");
            var ac=new Coordinate(a.get("longitude").asDouble(),a.get("latitude").asDouble());
            var bc=new Coordinate(b.get("longitude").asDouble(),b.get("latitude").asDouble());
            try(var temp=new TemporaryVerticesContainer()) {
                var from=service.createVertexFromCoordinate(temp,ac,null,List.of(TraverseMode.WALK),VertexCreationService.LocationType.FROM);
                var to=service.createVertexFromCoordinate(temp,bc,null,List.of(TraverseMode.WALK),VertexCreationService.LocationType.TO);
                temp.addEdgeCollection(SameEdgeAdjuster.adjust(from,to,graph));
                var req=RouteRequest.of().withFrom(GenericLocation.fromCoordinate(ac.y,ac.x)).withTo(GenericLocation.fromCoordinate(bc.y,bc.x)).withDateTime(Instant.parse(args[2])).withJourney(j->j.withAllModes(StreetMode.WALK)).buildRequest();
                var paths=new GraphPathFinder(null).getPaths(req,Set.of(from),Set.of(to));
                System.out.println("CASE "+name+" links "+from.getDegreeOut()+"/"+to.getDegreeIn());
                for(var path:paths) {
                    var types=new TreeMap<String,Integer>();double metres=0;
                    for(var edge:path.edges){types.merge(edge.getClass().getSimpleName(),1,Integer::sum);metres+=edge.getDistanceMeters();}
                    System.out.println("PATH metres="+metres+" types="+types);
                    for(var edge:path.edges) {
                        if(edge instanceof TemporaryPartialStreetEdge pe)System.out.println("TEMP parent="+pe.getParentEdge().getClass().getSimpleName()+" length="+edge.getDistanceMeters()+" parentLength="+pe.getParentEdge().getDistanceMeters());
                        else if(edge instanceof AreaEdge)System.out.println("AREA edge length="+edge.getDistanceMeters()+" dynamic="+!permanent.contains(edge));
                    }
                }
            }
        }
    }
}
