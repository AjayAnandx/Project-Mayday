import { useState, useCallback } from 'react'
import { Search, RefreshCw, BrainCircuit } from 'lucide-react'
import { useGraph } from '../../hooks/useGraph'
import { GraphCanvas } from './GraphCanvas'
import { NodeDetail } from './NodeDetail'
import { LearnedFeed } from './LearnedFeed'
import { ThoughtsView } from './ThoughtsView'
import { HealthView } from './HealthView'
import { SelfView } from './SelfView'
import { PrivacyView } from './PrivacyView'
import type { GraphNode, GraphData } from '../../types/graph'

export function BrainPanel() {
  const [view, setView] = useState<'graph' | 'learned' | 'thoughts' | 'health' | 'self' | 'privacy'>('graph')
  const { graphData, loading, error, fetchGraph, searchGraph, fetchNode } = useGraph()
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedNode, setSelectedNode] = useState<{ node: GraphNode; subgraph: GraphData } | null>(null)

  const handleSearch = useCallback((e: React.FormEvent) => {
    e.preventDefault()
    if (searchQuery.trim()) {
      void searchGraph(searchQuery.trim())
    }
  }, [searchQuery, searchGraph])

  const handleNodeClick = useCallback(async (nodeId: string) => {
    const result = await fetchNode(nodeId)
    if (result) {
      setSelectedNode(result)
    }
  }, [fetchNode])

  const handleNavigate = useCallback(async (nodeId: string) => {
    const result = await fetchNode(nodeId)
    if (result) {
      setSelectedNode(result)
    }
  }, [fetchNode])

  return (
    <div className="h-full flex flex-col">
      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 sm:gap-0 px-4 sm:px-6 py-2 sm:py-3 border-b border-surface1">
        <div className="flex items-center gap-2">
          <div className="w-6 sm:w-7 h-6 sm:h-7 rounded-lg bg-gradient-to-br from-green/30 to-purple-500/30 flex items-center justify-center shrink-0">
            <BrainCircuit className="h-3.5 sm:h-4 w-3.5 sm:w-4 text-green" />
          </div>
          <h2 className="text-xs sm:text-sm font-semibold text-text">Brain</h2>
          <div className="ml-2 flex items-center rounded-full bg-surface0 p-0.5" role="tablist">
            {(['graph', 'learned', 'thoughts', 'health', 'self', 'privacy'] as const).map((v) => (
              <button
                key={v}
                role="tab"
                aria-selected={view === v}
                onClick={() => setView(v)}
                className={`px-3 py-1 text-xs rounded-full transition-colors ${view === v ? 'bg-surface1 text-text' : 'text-overlay1 hover:text-text'}`}
              >
                {v === 'graph' ? 'Graph' : v === 'learned' ? 'Learned' : v === 'thoughts' ? 'Thoughts' : v === 'health' ? 'Health' : v === 'self' ? 'Self' : 'Privacy'}
              </button>
            ))}
          </div>
        </div>

        {view === 'graph' && <div className="flex items-center gap-2 sm:gap-3 w-full sm:w-auto">
          <form onSubmit={handleSearch} className="relative flex-1 sm:flex-none">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-overlay0" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search memory..."
              className="w-full sm:w-56 pl-9 pr-3 py-1.5 text-xs bg-surface0 border border-surface1 rounded-xl text-text placeholder-overlay0 focus:outline-none focus:ring-1 focus:ring-green/50 focus:border-green/50 transition-all"
            />
          </form>
          <button
            onClick={fetchGraph}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-overlay0 hover:text-text bg-surface0 hover:bg-surface1 rounded-full transition-colors shrink-0"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">Refresh</span>
          </button>
        </div>}
      </div>

      {view === 'learned' ? (
        <div className="flex-1 min-h-0"><LearnedFeed /></div>
      ) : view === 'thoughts' ? (
        <div className="flex-1 min-h-0"><ThoughtsView /></div>
      ) : view === 'health' ? (
        <div className="flex-1 min-h-0"><HealthView /></div>
      ) : view === 'self' ? (
        <div className="flex-1 min-h-0"><SelfView /></div>
      ) : view === 'privacy' ? (
        <div className="flex-1 min-h-0"><PrivacyView /></div>
      ) : (
      <div className="flex-1 relative">
        {loading && !graphData && (
          <div className="absolute inset-0 flex items-center justify-center">
            <div className="flex gap-1">
              <div className="w-2 h-2 bg-green rounded-full animate-bounce" style={{ animationDelay: '0ms' }} />
              <div className="w-2 h-2 bg-green rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
              <div className="w-2 h-2 bg-green rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
            </div>
          </div>
        )}

        {error && (
          <div className="absolute inset-0 flex items-center justify-center">
            <div className="text-center">
              <BrainCircuit className="h-10 w-10 text-overlay0 mx-auto mb-3" />
              <p className="text-sm text-overlay0">{error}</p>
              <button
                onClick={fetchGraph}
                className="mt-3 px-4 py-1.5 text-xs bg-green/10 text-green rounded-full hover:bg-green/20 transition-colors"
              >
                Retry
              </button>
            </div>
          </div>
        )}

        {!loading && !error && graphData && graphData.nodes.length === 0 && (
          <div className="absolute inset-0 flex items-center justify-center">
            <div className="text-center">
              <BrainCircuit className="h-12 w-12 text-overlay1 mx-auto mb-3" />
              <h3 className="text-base font-semibold text-text mb-1">Memory is empty</h3>
              <p className="text-xs text-overlay0 max-w-xs">
                Your knowledge graph will populate automatically as you create todos, events, and chat with Mayday.
              </p>
            </div>
          </div>
        )}

        {graphData && graphData.nodes.length > 0 && (
          <GraphCanvas
            nodes={graphData.nodes}
            edges={graphData.edges}
            onNodeClick={handleNodeClick}
            selectedNodeId={selectedNode?.node.id}
          />
        )}

        {selectedNode && (
          <NodeDetail
            node={selectedNode.node}
            subgraph={selectedNode.subgraph}
            onClose={() => setSelectedNode(null)}
            onNavigate={handleNavigate}
          />
        )}
      </div>
      )}
    </div>
  )
}
