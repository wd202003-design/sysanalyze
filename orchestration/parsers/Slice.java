import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.*;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.*;
import javax.tools.*;

class Slice {
    static String encode(String value) {
        return Base64.getEncoder().encodeToString(value.getBytes(StandardCharsets.UTF_8));
    }

    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) System.exit(40);
        var input = new DataInputStream(new BufferedInputStream(System.in));
        try (var files = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            while (true) {
                var header = input.readNBytes(Integer.BYTES);
                if (header.length == 0) return;
                if (header.length != Integer.BYTES) throw new EOFException();
                var blob = new byte[ByteBuffer.wrap(header).getInt()];
                input.readFully(blob);
                var source = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(blob)).toString();
                parse(compiler, files, source);
                // Base64 fields never contain line breaks. Empty files still get a terminator.
                System.out.println();
            }
        }
    }

    static void parse(JavaCompiler compiler, StandardJavaFileManager files, String source) throws IOException {
        var file = new SimpleJavaFileObject(URI.create("mem:///Source.java"), JavaFileObject.Kind.SOURCE) {
            public CharSequence getCharContent(boolean ignore) { return source; }
        };
        var errors = new DiagnosticCollector<JavaFileObject>();
        var task = (JavacTask)compiler.getTask(null, files, errors, List.of("-proc:none"), null, List.of(file));
        var unit = task.parse().iterator().next();
        if (errors.getDiagnostics().stream().anyMatch(d -> d.getKind() == Diagnostic.Kind.ERROR)) System.exit(1);
        var positions = Trees.instance(task).getSourcePositions();
        new TreeScanner<Void,Void>() {
            public Void visitMethod(MethodTree node, Void unused) {
                var names = new TreeSet<String>();
                unit.getImports().forEach(i -> names.add("import:" + i.getQualifiedIdentifier()));
                names.add("enclosing Java type");
                new TreeScanner<Void, Void>() {
                    public Void visitIdentifier(IdentifierTree id, Void unused) {
                        names.add(id.getName().toString());
                        return null;
                    }
                    public Void visitMemberSelect(MemberSelectTree select, Void unused) {
                        names.add(select.getIdentifier().toString());
                        return super.visitMemberSelect(select, unused);
                    }
                }.scan(node, null);
                long first = positions.getStartPosition(unit,node);
                long end = positions.getEndPosition(unit,node) - 1;
                if (first >= 0 && end >= first) {
                    System.out.println(encode(node.getName().toString()) + "\t" +
                        unit.getLineMap().getLineNumber(first) + "\t" + unit.getLineMap().getLineNumber(end) +
                        "\t" + encode(node.toString()) + "\t" + encode(source.substring((int)first,(int)end+1)) + "\t" + encode(String.join("\n", names)) + "\t" + Runtime.version());
                }
                return super.visitMethod(node, unused);
            }
        }.scan(unit, null);
    }
}
