import java.util.List;
import org.apache.rocketmq.acl.common.AclClientRPCHook;
import org.apache.rocketmq.acl.common.SessionCredentials;
import org.apache.rocketmq.common.MQVersion;
import org.apache.rocketmq.remoting.netty.NettyClientConfig;
import org.apache.rocketmq.remoting.netty.NettyRemotingClient;
import org.apache.rocketmq.remoting.protocol.RemotingCommand;
import org.apache.rocketmq.remoting.protocol.RemotingSerializable;
import org.apache.rocketmq.remoting.protocol.RequestCode;
import org.apache.rocketmq.remoting.protocol.ResponseCode;
import org.apache.rocketmq.remoting.protocol.header.namesrv.GetRouteInfoRequestHeader;
import org.apache.rocketmq.remoting.protocol.route.TopicRouteData;

/** Exercise the actual pinned SDK TLS path without receiving or publishing messages. */
public final class AdapterRouteProbe {
    public static void main(String[] args) throws Exception {
        String endpoint = args[0];
        if (!"harbor.tokenfair.cn:54876".equals(endpoint)) {
            throw new IllegalArgumentException("Unexpected Remoting endpoint");
        }
        System.setProperty(RemotingCommand.REMOTING_VERSION_KEY, Integer.toString(MQVersion.CURRENT_VERSION));
        NettyClientConfig config = new NettyClientConfig();
        config.setUseTLS(true);
        NettyRemotingClient client = new NettyRemotingClient(config);
        client.registerRPCHook(new AclClientRPCHook(new SessionCredentials(
                System.getenv("GSPLAT_MQ_USERNAME"), System.getenv("GSPLAT_MQ_PASSWORD"))));
        client.start();
        try {
            for (String suffix : List.of("TASK_TOPIC", "RESULT_TOPIC", "CANCEL_TOPIC")) {
                String topic = System.getenv("GSPLAT_MQ_" + suffix);
                GetRouteInfoRequestHeader header = new GetRouteInfoRequestHeader();
                header.setTopic(topic);
                header.setAcceptStandardJsonOnly(true);
                RemotingCommand response = client.invokeSync(endpoint,
                        RemotingCommand.createRequestCommand(RequestCode.GET_ROUTEINFO_BY_TOPIC, header), 5000);
                if (response.getCode() != ResponseCode.SUCCESS) {
                    throw new IllegalStateException("Route rejected for " + topic + ": " + response.getCode());
                }
                var route = RemotingSerializable.decode(response.getBody(), TopicRouteData.class);
                var addresses = route.getBrokerDatas().stream()
                        .flatMap(broker -> broker.getBrokerAddrs().values().stream()).distinct().toList();
                if (!addresses.equals(List.of(endpoint)) || route.getQueueDatas().isEmpty()) {
                    throw new IllegalStateException("Unexpected advertised broker route for " + topic);
                }
                System.out.println("SDK TLS route verified: " + topic);
            }
        } finally {
            client.shutdown();
        }
    }
}
