package tools

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"example.com/team/llm-gateway/internal/llm"
	montygo "github.com/fugue-labs/monty-go"
)

// ---------- run_python ----------
//
// 모델이 짠 파이썬 코드를 WASM 샌드박스에서 실행한다.
//
//	Go 프로세스
//	└─ wazero (Go 로 만든 WASM 런타임)
//	   └─ monty.wasm (Rust 로 만든 파이썬 인터프리터를 WASM 으로 컴파일한 것)
//	      └─ 모델이 짠 코드 (인터프리터에 들어가는 문자열일 뿐)
//
// WASM 코드는 자기 메모리(바이트 배열 하나) 밖을 건드릴 수 없고, syscall 명령도 없다.
// 바깥과 닿는 길은 호스트(우리)가 넘겨준 함수뿐인데, 여기선 print 출력만 받는다.
// 그래서 파일·환경변수 접근은 에러, socket 같은 모듈은 아예 없다.

// 실행 한도. 넘으면 실행이 멈추고 에러가 모델에게 돌아간다.
const (
	pyTimeout   = 3 * time.Second // 벽시계 기준 최대 시간 (ctx 로 강제 종료)
	pyMaxMemory = 32 << 20        // 32MiB
	pyMaxDepth  = 200             // 재귀 깊이
	pyMaxOutput = 4 << 10         // print 출력은 4KiB 까지만 모델에게 돌려준다 (토큰 절약)
)

// RunPython 은 run_python 도구다. NewRunPython 으로 만든다.
type RunPython struct {
	runner *montygo.Runner // WASM 모듈을 한 번 컴파일해 둔 것. 여러 요청이 같이 써도 된다
}

// NewRunPython 은 WASM 인터프리터를 컴파일한다 (1초 정도 걸려서 서버 시작 때 한 번만 한다).
func NewRunPython() (*RunPython, error) {
	r, err := montygo.New()
	if err != nil {
		return nil, fmt.Errorf("python sandbox: %w", err)
	}
	return &RunPython{runner: r}, nil
}

// Close 는 WASM 런타임을 정리한다.
func (p *RunPython) Close() error { return p.runner.Close() }

// Def 는 run_python 정의다. 인자는 {"code": "…"}.
func (p *RunPython) Def() llm.ToolDef {
	return def("run_python",
		"파이썬 코드를 격리된 샌드박스에서 실행하고 print 출력을 돌려준다. "+
			"계산, 날짜 계산, 문자열·JSON 처리처럼 정확한 답이 필요할 때 사용한다. "+
			"결과는 print 로 출력한다. 표준 모듈(math, json, re, datetime 등)만 쓸 수 있고 파일·네트워크·외부 라이브러리는 쓸 수 없다.",
		`{"type":"object","properties":{"code":{"type":"string","description":"실행할 파이썬 코드"}},"required":["code"]}`)
}

// pyResult 는 결과 JSON 이다.
type pyResult struct {
	Stdout string `json:"stdout"`
	Result any    `json:"result,omitempty"` // 마지막 줄이 식이면 그 값 (예: "x * 2" → 6)
	Error  string `json:"error,omitempty"`  // 파이썬 예외·한도 초과 메시지
}

// Call 은 코드를 실행한다.
// 결과: {"stdout":"1060\n"} / 에러: {"stdout":"","error":"…ZeroDivisionError: division by zero"}
func (p *RunPython) Call(ctx context.Context, args string) (string, error) {
	// 1. 인자 검사
	var in struct {
		Code string `json:"code"`
	}
	if err := json.Unmarshal([]byte(args), &in); err != nil {
		return "", fmt.Errorf("invalid arguments: %w", err)
	}
	if strings.TrimSpace(in.Code) == "" {
		return "", errors.New("code is required")
	}

	// 2. 실행. 요청마다 새 WASM 인스턴스가 만들어져서 실행끼리 상태가 섞이지 않는다.
	//    ctx 가 끝나면(시간 초과·사용자가 끊음) wazero 가 실행 중인 코드를 강제로 멈춘다.
	ctx, cancel := context.WithTimeout(ctx, pyTimeout)
	defer cancel()
	var out strings.Builder
	value, err := p.runner.Execute(ctx, in.Code, nil,
		montygo.WithPrintFunc(func(s string) {
			if out.Len() < pyMaxOutput {
				out.WriteString(s)
			}
		}),
		montygo.WithLimits(montygo.Limits{
			MaxDuration:       pyTimeout,
			MaxMemoryBytes:    pyMaxMemory,
			MaxRecursionDepth: pyMaxDepth,
		}),
	)

	// 3. 사용자가 끊은 경우만 진짜 에러. 코드가 틀린 건 모델이 보고 고칠 수 있게 결과로 돌려준다.
	if ctx.Err() == context.Canceled {
		return "", ctx.Err()
	}
	res := pyResult{Stdout: truncate(out.String(), pyMaxOutput), Result: value}
	if err != nil {
		res.Error = err.Error()
	}
	b, err := json.Marshal(res)
	return string(b), err
}

// truncate 는 s 가 n 바이트를 넘으면 자르고 표시를 붙인다. (UTF-8 글자 중간에서 자르지 않는다)
func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	s = strings.ToValidUTF8(s[:n], "")
	return s + "\n…(출력이 길어서 잘림)"
}
