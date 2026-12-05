import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/** Source launcher kept for the documented single-file coding host command. */
public final class CodingHostPipe {
    private CodingHostPipe() {}

    public static void main(String[] args) throws Exception {
        String source = System.getProperty("jdk.launcher.sourcefile", "CodingHostPipe.java");
        Path relay = Path.of(source).toAbsolutePath().getParent()
                .resolve(Path.of("aep", "pipe", "CodingHostPipe.java"));
        List<String> command = new ArrayList<>();
        command.add(ProcessHandle.current().info().command().orElseThrow());
        command.add(relay.toString());
        command.addAll(List.of(args));
        Process process = new ProcessBuilder(command).inheritIO().start();
        try {
            int status = process.waitFor();
            if (status != 0) {
                System.exit(status);
            }
        } finally {
            if (process.isAlive()) {
                process.destroyForcibly();
            }
        }
    }
}
