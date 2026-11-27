package main

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"encoding/json"
	"go/ast"
	"go/format"
	"go/parser"
	"go/token"
	"io"
	"os"
	"runtime"
	"sort"
)

type Symbol struct {
	Name         string
	First, Last  int
	Syntax, Text string
	Names        []string
	Version      string
}

func main() {
	in := bufio.NewReader(os.Stdin)
	out := json.NewEncoder(os.Stdout)
	for {
		var size uint32
		err := binary.Read(in, binary.BigEndian, &size)
		if err == io.EOF {
			return
		}
		if err != nil {
			os.Exit(1)
		}
		source := make([]byte, size)
		if _, err := io.ReadFull(in, source); err != nil {
			os.Exit(1)
		}
		if err := out.Encode(symbols(source)); err != nil {
			os.Exit(1)
		}
	}
}

func symbols(source []byte) []Symbol {
	set := token.NewFileSet()
	file, err := parser.ParseFile(set, "source.go", source, parser.SkipObjectResolution)
	if err != nil {
		os.Exit(1)
	}
	result := []Symbol{}
	for _, decl := range file.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok {
			continue
		}
		var syntax bytes.Buffer
		if err := format.Node(&syntax, token.NewFileSet(), fn); err != nil {
			os.Exit(1)
		}
		names := map[string]bool{}
		for _, spec := range file.Imports {
			names["import:"+spec.Path.Value] = true
		}
		ast.Inspect(fn, func(n ast.Node) bool {
			if id, ok := n.(*ast.Ident); ok && id.Name != fn.Name.Name {
				names[id.Name] = true
			}
			return true
		})
		refs := []string{}
		for name := range names {
			refs = append(refs, name)
		}
		sort.Strings(refs)
		result = append(result, Symbol{fn.Name.Name, set.PositionFor(fn.Pos(), false).Line, set.PositionFor(fn.End(), false).Line, syntax.String(), string(source[set.PositionFor(fn.Pos(), false).Offset:set.PositionFor(fn.End(), false).Offset]), refs, runtime.Version()})
	}
	return result
}
