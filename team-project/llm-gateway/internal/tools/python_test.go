package tools

// go test ./internal/tools -run Python -v

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
)

// sandbox 는 테스트 전체가 같이 쓰는 RunPython 이다. 컴파일이 1초쯤 걸려서 처음 한 번만 만든다.
var sandbox = sync.OnceValues(NewRunPython)

// runPy 는 코드를 실행하고 결과 JSON 을 pyResult 로 풀어 돌려준다.
func runPy(t *testing.T, code string) pyResult {
	t.Helper()
	p, err := sandbox()
	if err != nil {
		t.Fatal(err)
	}

	args, _ := json.Marshal(map[string]string{"code": code})
	out, err := p.Call(context.Background(), string(args))
	if err != nil {
		t.Fatalf("call: %v", err)
	}
	var res pyResult
	if err := json.Unmarshal([]byte(out), &res); err != nil {
		t.Fatalf("bad json %s: %v", out, err)
	}
	return res
}

func TestPythonPrint(t *testing.T) {
	res := runPy(t, "print(sum(p for p in range(2, 101) if all(p % d for d in range(2, p))))")
	if res.Stdout != "1060\n" || res.Error != "" {
		t.Fatalf("%+v", res)
	}
}

func TestPythonLastExpression(t *testing.T) {
	res := runPy(t, "x = 3\nx * 2")
	if res.Result != float64(6) { // JSON 숫자는 float64 로 풀린다
		t.Fatalf("%+v", res)
	}
}

// 코드가 틀리면 Go 에러가 아니라 결과의 error 로 돌려준다 → 모델이 보고 고칠 수 있다.
func TestPythonException(t *testing.T) {
	res := runPy(t, "print('before')\n1 / 0")
	if res.Stdout != "before\n" || !strings.Contains(res.Error, "ZeroDivisionError") {
		t.Fatalf("%+v", res)
	}
}

// 샌드박스가 막아야 하는 것들. 전부 error 로 끝나야 한다.
func TestPythonBlocked(t *testing.T) {
	cases := map[string]string{
		"무한 루프":  "while True:\n    pass",
		"메모리 폭탄": "x = 'a' * 10**9",
		"깊은 재귀":  "def f(n):\n    return f(n + 1)\nf(0)",
		"파일 읽기":  "from pathlib import Path\nPath('/etc/passwd').read_text()",
		"환경변수":   "import os\nos.getenv('HOME')",
		"네트워크":   "import socket",
	}
	for name, code := range cases {
		t.Run(name, func(t *testing.T) {
			if res := runPy(t, code); res.Error == "" {
				t.Fatalf("not blocked: %+v", res)
			}
		})
	}
}

func TestPythonLongOutput(t *testing.T) {
	res := runPy(t, "print('a' * 100000)")
	if len(res.Stdout) > pyMaxOutput+100 || !strings.HasSuffix(res.Stdout, "(출력이 길어서 잘림)") {
		t.Fatalf("len=%d", len(res.Stdout))
	}
}
