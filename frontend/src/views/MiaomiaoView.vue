<template>
  <div class="miaomiao-page">
    <!-- 顶部概览头 -->
    <header class="page-header">
      <div class="hero-left">
        <div class="title-row">
          <h2 class="page-title">妙妙工具</h2>
          <span class="live-pill">
            <span class="live-dot"></span>
            {{ lastSyncLabel ? `更新于 ${lastSyncLabel}` : '数据就绪中' }}
          </span>
        </div>
        <p class="page-subtitle">领地排行 · 标记点目录 · 服务器地标 · 地铁线路 · 区域性能（MSPT/TPS）· 实用计算</p>
      </div>
      <div class="header-actions">
        <el-button size="small" :loading="refreshing" @click="refreshData">
          {{ authStore.isLoggedIn ? '同步 BlueMap' : '刷新数据' }}
        </el-button>
        <router-link to="/player-tracking" class="el-button el-button--small hero-link">玩家列表</router-link>
      </div>
    </header>

    <!-- 可点击切换 Tab 的 KPI 行 -->
    <section class="kpi-grid" aria-label="数据概览">
      <button
        type="button"
        class="kpi-card"
        :class="{ active: activeTab === 'residences' }"
        @click="switchTab('residences')"
      >
        <div class="kpi-top">
          <span class="kpi-label">领地总数</span>
          <span class="kpi-tag accent">排行</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-1)">{{ playerStore.residences.length }}</div>
        <div class="kpi-sub">
          {{ totalResidenceArea > 0 ? `总面积 ${formatArea(totalResidenceArea)} 块² · ${playerStore.ownerRankings.length} 位地主` : '按面积 / 所有者浏览' }}
        </div>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: activeTab === 'markers' }"
        @click="switchTab('markers')"
      >
        <div class="kpi-top">
          <span class="kpi-label">标记点</span>
          <span class="kpi-tag info">目录</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-2)">{{ playerStore.markers.length }}</div>
        <div class="kpi-sub">支持跨维度搜索与坐标复制</div>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: activeTab === 'landmarks' }"
        @click="switchTab('landmarks')"
      >
        <div class="kpi-top">
          <span class="kpi-label">服务器地标</span>
          <span class="kpi-tag warn">分类</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-3)">{{ playerStore.landmarks.length }}</div>
        <div class="kpi-sub">{{ playerStore.landmarkTypes.length }} 个分类标签</div>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: activeTab === 'metro' }"
        @click="switchTab('metro')"
      >
        <div class="kpi-top">
          <span class="kpi-label">地铁线路</span>
          <span class="kpi-tag success">交通</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-4)">{{ playerStore.metroLines.length }}</div>
        <div class="kpi-sub">{{ playerStore.metroStations.length }} 个站点</div>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: activeTab === 'mspt' }"
        @click="switchTab('mspt')"
      >
        <div class="kpi-top">
          <span class="kpi-label">区域性能</span>
          <span class="kpi-tag" :class="perfSummary ? perfSummary.tagClass : 'muted'">
            {{ perfSummary ? perfSummary.tagLabel : '监控' }}
          </span>
        </div>
        <div class="kpi-value" :style="{ color: perfSummary ? perfSummary.color : 'var(--chart-5)' }">
          {{ perfSummary ? perfSummary.avgMspt.toFixed(1) : '--' }}
          <span v-if="perfSummary" class="kpi-denom">ms</span>
        </div>
        <div class="kpi-sub">
          {{ perfSummary ? `均值 TPS ${perfSummary.avgTps.toFixed(1)} · ${playerStore.regions.length} 区域` : `${playerStore.regions.length} 个监控区域` }}
        </div>
      </button>
    </section>

    <!-- 主内容卡片 -->
    <div class="main-panel">
      <el-tabs v-model="activeTab" class="mm-tabs" @tab-change="onTabChange">
        <!-- Tab 1: 领地排行榜 -->
        <el-tab-pane name="residences">
          <template #label>
            <span>领地排行榜 <span class="tab-badge" v-if="playerStore.residences.length">{{ playerStore.residences.length }}</span></span>
          </template>

          <div class="toolbar-card">
            <div class="toolbar-row">
              <el-radio-group v-model="resSort" size="small" @change="resetResPage">
                <el-radio-button value="area">按面积</el-radio-button>
                <el-radio-button value="name">按名称</el-radio-button>
                <el-radio-button value="owner">所有者榜</el-radio-button>
              </el-radio-group>
              <el-input
                v-model="resSearch"
                placeholder="搜索领地名、所有者或维度..."
                size="small"
                clearable
                class="search-input"
                @input="resetResPage"
              />
              <el-button
                v-if="resSearch || resWorld !== 'all'"
                size="small"
                text
                @click="resSearch = ''; resWorld = 'all'; resetResPage()"
              >重置筛选</el-button>
            </div>
            <div class="chip-row" v-if="resWorldStats.length > 0">
              <button
                type="button"
                class="chip-btn"
                :class="{ active: resWorld === 'all' }"
                @click="resWorld = 'all'; resetResPage()"
              >
                全部维度 ({{ playerStore.residences.length }})
              </button>
              <button
                v-for="w in resWorldStats"
                :key="w.world"
                type="button"
                class="chip-btn"
                :class="{ active: resWorld === w.world }"
                @click="resWorld = w.world; resetResPage()"
              >
                <span class="chip-dot" :style="{ background: w.color }"></span>
                {{ w.label }} ({{ w.count }})
              </button>
            </div>
          </div>

          <!-- 所有者排行视图 -->
          <div v-if="resSort === 'owner'" class="owner-section">
            <div v-if="tabLoading.residences" class="skeleton-box">
              <el-skeleton :rows="5" animated />
            </div>
            <div v-else-if="filteredOwners.length === 0" class="empty-hint">暂无匹配的领地所有者</div>
            <div v-else class="owner-grid">
              <button
                v-for="(o, i) in filteredOwners.slice(0, 60)"
                :key="o.owner"
                type="button"
                class="owner-card"
                @click="filterByOwner(o.owner)"
              >
                <div class="owner-top">
                  <span class="rank-badge" :class="rankClass(i)">{{ i + 1 }}</span>
                  <span class="owner-name">{{ o.owner }}</span>
                  <span class="owner-area">{{ formatArea(o.totalArea) }} 块²</span>
                </div>
                <div class="bar-track">
                  <div
                    class="bar-fill"
                    :style="{ width: `${Math.max(4, Math.round((o.totalArea / maxOwnerArea) * 100))}%` }"
                  ></div>
                </div>
                <div class="owner-meta">{{ o.count }} 块领地 · 点击查看名下领地</div>
              </button>
            </div>
          </div>

          <!-- 领地表格视图 -->
          <template v-else>
            <div v-if="tabLoading.residences && playerStore.residences.length === 0" class="skeleton-box">
              <el-skeleton :rows="6" animated />
            </div>
            <el-table
              v-else
              :data="pagedResidences"
              stripe
              size="small"
              max-height="560"
              class="clickable-table"
              empty-text="暂无匹配的领地数据"
              @row-click="openResidenceDetail"
            >
              <el-table-column label="#" width="56" align="center">
                <template #default="{ $index }">
                  <span class="rank-badge rank-badge-sm" :class="rankClass((resPage - 1) * resPageSize + $index)">
                    {{ (resPage - 1) * resPageSize + $index + 1 }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="世界" width="84">
                <template #default="{ row }">
                  <span class="world-tag" :class="worldTagClass(row.world)">
                    {{ playerStore.getWorldLabel(row.world || 'world') }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column prop="label" label="领地名" min-width="150" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="cell-strong">{{ row.label }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="owner" label="所有者" min-width="110" show-overflow-tooltip>
                <template #default="{ row }">
                  <button
                    type="button"
                    class="inline-link"
                    @click.stop="filterByOwner(row.owner)"
                  >{{ row.owner || '未知' }}</button>
                </template>
              </el-table-column>
              <el-table-column label="面积 (块²)" min-width="150">
                <template #default="{ row }">
                  <div class="area-cell">
                    <span class="mono-num">{{ formatArea(row.area) }}</span>
                    <div class="mini-bar">
                      <div
                        class="mini-bar-fill"
                        :style="{ width: `${Math.max(3, Math.round(((row.area || 0) / maxResArea) * 100))}%` }"
                      ></div>
                    </div>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="坐标" min-width="165">
                <template #default="{ row }">
                  <span v-if="row.position" class="mono-num coord-text">
                    {{ fmtPos(row.position) }}
                  </span>
                  <span v-else class="na">--</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="132" align="right">
                <template #default="{ row }">
                  <el-button
                    v-if="row.position"
                    size="small"
                    text
                    type="primary"
                    @click.stop="copyText(fmtPos(row.position), '坐标已复制')"
                  >坐标</el-button>
                  <el-button
                    size="small"
                    text
                    @click.stop="copyText(`/res tp ${row.label}`, '传送指令已复制')"
                  >TP</el-button>
                </template>
              </el-table-column>
            </el-table>

            <div class="table-pagination" v-if="filteredResidences.length > 0">
              <span class="result-hint">共 {{ filteredResidences.length }} 块领地 · 点击行查看详情</span>
              <el-pagination
                v-model:current-page="resPage"
                v-model:page-size="resPageSize"
                :page-sizes="[50, 100, 200]"
                :total="filteredResidences.length"
                layout="sizes, prev, pager, next"
                background
                small
              />
            </div>
          </template>
        </el-tab-pane>

        <!-- Tab 2: 标记点目录 -->
        <el-tab-pane name="markers">
          <template #label>
            <span>标记点目录 <span class="tab-badge" v-if="playerStore.markers.length">{{ playerStore.markers.length }}</span></span>
          </template>

          <div class="toolbar-card">
            <div class="toolbar-row">
              <el-input
                v-model="mkSearch"
                placeholder="搜索标记点名称、描述或维度..."
                size="small"
                clearable
                class="search-input"
              />
              <div class="seg-tabs" role="tablist" aria-label="视图模式">
                <button type="button" class="seg-btn" :class="{ active: mkView === 'card' }" @click="mkView = 'card'">卡片</button>
                <button type="button" class="seg-btn" :class="{ active: mkView === 'table' }" @click="mkView = 'table'">列表</button>
              </div>
              <span class="mk-count">{{ filteredMarkers.length }} 个</span>
            </div>
            <div class="chip-row" v-if="mkWorldStats.length > 0">
              <button type="button" class="chip-btn" :class="{ active: mkWorld === 'all' }" @click="mkWorld = 'all'">
                全部维度 ({{ playerStore.markers.length }})
              </button>
              <button
                v-for="w in mkWorldStats"
                :key="w.world"
                type="button"
                class="chip-btn"
                :class="{ active: mkWorld === w.world }"
                @click="mkWorld = w.world"
              >
                <span class="chip-dot" :style="{ background: w.color }"></span>
                {{ w.label }} ({{ w.count }})
              </button>
            </div>
          </div>

          <div v-if="tabLoading.markers && playerStore.markers.length === 0" class="skeleton-box">
            <el-skeleton :rows="6" animated />
          </div>
          <template v-else-if="mkView === 'card'">
            <div class="markers-grid" v-if="pagedMarkers.length > 0">
              <article
                v-for="mk in pagedMarkers"
                :key="mk.id"
                class="marker-card"
                @click="openPointDetail('标记点', mk)"
              >
                <div class="mk-head">
                  <span class="world-tag world-tag-sm" :class="worldTagClass(mk.world)">
                    {{ playerStore.getWorldLabel(mk.world || 'world') }}
                  </span>
                  <span class="mk-name">{{ mk.label }}</span>
                </div>
                <div class="mk-pos mono-num" v-if="mk.position">
                  <span>{{ fmtPos(mk.position) }}</span>
                  <button
                    type="button"
                    class="copy-mini"
                    @click.stop="copyText(fmtPos(mk.position), '坐标已复制')"
                  >复制</button>
                </div>
                <div class="mk-detail" v-if="mk.detail">{{ mk.detail }}</div>
              </article>
            </div>
            <div v-else class="empty-hint">没有匹配的标记点</div>
          </template>
          <el-table
            v-else
            :data="pagedMarkers"
            stripe
            size="small"
            max-height="560"
            class="clickable-table"
            empty-text="没有匹配的标记点"
            @row-click="(row: any) => openPointDetail('标记点', row)"
          >
            <el-table-column label="世界" width="84">
              <template #default="{ row }">
                <span class="world-tag" :class="worldTagClass(row.world)">
                  {{ playerStore.getWorldLabel(row.world || 'world') }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="label" label="标记名称" min-width="180" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="cell-strong">{{ row.label }}</span>
              </template>
            </el-table-column>
            <el-table-column label="坐标" width="165">
              <template #default="{ row }">
                <span v-if="row.position" class="mono-num coord-text">{{ fmtPos(row.position) }}</span>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column prop="detail" label="说明" min-width="180" show-overflow-tooltip />
            <el-table-column label="操作" width="80" align="right">
              <template #default="{ row }">
                <el-button
                  v-if="row.position"
                  size="small"
                  text
                  type="primary"
                  @click.stop="copyText(fmtPos(row.position), '坐标已复制')"
                >复制</el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="table-pagination" v-if="filteredMarkers.length > mkPageSize">
            <span class="result-hint">共 {{ filteredMarkers.length }} 个标记点</span>
            <el-pagination
              v-model:current-page="mkPage"
              :page-size="mkPageSize"
              :total="filteredMarkers.length"
              layout="prev, pager, next"
              background
              small
            />
          </div>
        </el-tab-pane>

        <!-- Tab 3: 服务器地标 -->
        <el-tab-pane name="landmarks">
          <template #label>
            <span>服务器地标 <span class="tab-badge" v-if="playerStore.landmarks.length">{{ playerStore.landmarks.length }}</span></span>
          </template>

          <div class="toolbar-card">
            <div class="toolbar-row">
              <el-input
                v-model="lmSearch"
                placeholder="搜索地标名称、类型或说明..."
                size="small"
                clearable
                class="search-input"
              />
              <div class="seg-tabs" role="tablist" aria-label="视图模式">
                <button type="button" class="seg-btn" :class="{ active: lmView === 'card' }" @click="lmView = 'card'">卡片</button>
                <button type="button" class="seg-btn" :class="{ active: lmView === 'table' }" @click="lmView = 'table'">列表</button>
              </div>
              <span class="mk-count">{{ filteredLandmarks.length }} / {{ playerStore.landmarks.length }} 个</span>
            </div>

            <div class="chip-row" v-if="lmWorldStats.length > 0">
              <button type="button" class="chip-btn" :class="{ active: lmWorld === 'all' }" @click="lmWorld = 'all'">
                全部维度 ({{ playerStore.landmarks.length }})
              </button>
              <button
                v-for="w in lmWorldStats"
                :key="w.world"
                type="button"
                class="chip-btn"
                :class="{ active: lmWorld === w.world }"
                @click="lmWorld = w.world"
              >
                <span class="chip-dot" :style="{ background: w.color }"></span>
                {{ w.label }} ({{ w.count }})
              </button>
            </div>

            <div class="chip-row" v-if="playerStore.landmarkTypes.length > 0">
              <button
                type="button"
                class="chip-btn"
                :class="{ active: activeLandmarkType === '' }"
                @click="activeLandmarkType = ''"
              >
                全部分类
              </button>
              <button
                v-for="t in playerStore.landmarkTypes"
                :key="t.type"
                type="button"
                class="chip-btn"
                :class="{ active: activeLandmarkType === t.type }"
                @click="activeLandmarkType = activeLandmarkType === t.type ? '' : t.type"
              >
                {{ t.type }} ({{ t.count }})
              </button>
            </div>
          </div>

          <div v-if="tabLoading.landmarks && playerStore.landmarks.length === 0" class="skeleton-box">
            <el-skeleton :rows="6" animated />
          </div>
          <template v-else-if="lmView === 'card'">
            <div class="markers-grid" v-if="pagedLandmarks.length > 0">
              <article
                v-for="lm in pagedLandmarks"
                :key="lm.id"
                class="marker-card"
                @click="openPointDetail('服务器地标', lm)"
              >
                <div class="mk-head">
                  <span class="world-tag world-tag-sm" :class="worldTagClass(lm.world)">
                    {{ playerStore.getWorldLabel(lm.world || 'world') }}
                  </span>
                  <span class="mk-name">{{ lm.label }}</span>
                </div>
                <div class="mk-pos mono-num" v-if="lm.position">
                  <span>{{ fmtPos(lm.position) }}</span>
                  <button
                    type="button"
                    class="copy-mini"
                    @click.stop="copyText(fmtPos(lm.position), '坐标已复制')"
                  >复制</button>
                </div>
                <div class="mk-detail" v-if="lm.type"><span class="lm-type-badge">{{ lm.type }}</span></div>
                <div class="mk-detail" v-if="lm.detail">{{ lm.detail }}</div>
              </article>
            </div>
            <div v-else class="empty-hint">没有匹配的地标</div>
          </template>
          <el-table
            v-else
            :data="pagedLandmarks"
            stripe
            size="small"
            max-height="560"
            class="clickable-table"
            empty-text="没有匹配的地标"
            @row-click="(row: any) => openPointDetail('服务器地标', row)"
          >
            <el-table-column label="世界" width="84">
              <template #default="{ row }">
                <span class="world-tag" :class="worldTagClass(row.world)">
                  {{ playerStore.getWorldLabel(row.world || 'world') }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="label" label="地标名" min-width="160" show-overflow-tooltip>
              <template #default="{ row }"><span class="cell-strong">{{ row.label }}</span></template>
            </el-table-column>
            <el-table-column label="分类" width="120">
              <template #default="{ row }">
                <span v-if="row.type" class="lm-type-badge">{{ row.type }}</span>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column label="坐标" width="165">
              <template #default="{ row }">
                <span v-if="row.position" class="mono-num coord-text">{{ fmtPos(row.position) }}</span>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column prop="detail" label="说明" min-width="160" show-overflow-tooltip />
            <el-table-column label="操作" width="80" align="right">
              <template #default="{ row }">
                <el-button
                  v-if="row.position"
                  size="small"
                  text
                  type="primary"
                  @click.stop="copyText(fmtPos(row.position), '坐标已复制')"
                >复制</el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="table-pagination" v-if="filteredLandmarks.length > lmPageSize">
            <span class="result-hint">共 {{ filteredLandmarks.length }} 个地标</span>
            <el-pagination
              v-model:current-page="lmPage"
              :page-size="lmPageSize"
              :total="filteredLandmarks.length"
              layout="prev, pager, next"
              background
              small
            />
          </div>
        </el-tab-pane>

        <!-- Tab 4: 地铁线路 -->
        <el-tab-pane name="metro">
          <template #label>
            <span>地铁线路 <span class="tab-badge" v-if="playerStore.metroLines.length">{{ playerStore.metroLines.length }}</span></span>
          </template>

          <div class="toolbar-card">
            <div class="toolbar-row">
              <el-input
                v-model="metroSearch"
                placeholder="搜索线路名称、站点名称或说明..."
                size="small"
                clearable
                class="search-input"
              />
              <span class="mk-count">{{ filteredMetroLines.length }} 条线路 · {{ filteredMetroStations.length }} 个站点</span>
            </div>
          </div>

          <div v-if="tabLoading.metro && playerStore.metroLines.length === 0 && playerStore.metroStations.length === 0" class="skeleton-box">
            <el-skeleton :rows="5" animated />
          </div>
          <template v-else>
            <div v-if="filteredMetroLines.length === 0 && filteredMetroStations.length === 0" class="empty-hint">
              暂无匹配的地铁线路或站点数据
            </div>

            <div class="metro-lines-list" v-if="filteredMetroLines.length > 0">
              <article
                v-for="line in filteredMetroLines"
                :key="line.id"
                class="metro-line-card"
                :style="{ '--line-color': line.line_color || '#B08D57' }"
              >
                <div class="metro-line-header">
                  <span class="metro-line-dot" :style="{ background: line.line_color || '#B08D57' }"></span>
                  <span class="metro-line-name">{{ line.label }}</span>
                  <span class="world-tag world-tag-sm" :class="worldTagClass(line.world)">
                    {{ playerStore.getWorldLabel(line.world || 'world') }}
                  </span>
                </div>
                <div class="metro-line-detail" v-if="line.detail">{{ line.detail }}</div>
                <div class="metro-line-meta">
                  <span v-if="line.line && line.line.length">途经 {{ line.line.length }} 个路径节点</span>
                  <span v-if="getLineStart(line)" class="mono-num">
                    起点 {{ fmtPos(getLineStart(line)!) }}
                    <button
                      type="button"
                      class="copy-mini"
                      @click="copyText(fmtPos(getLineStart(line)!), '起点坐标已复制')"
                    >复制</button>
                  </span>
                  <span v-if="getLineEnd(line)" class="mono-num">
                    终点 {{ fmtPos(getLineEnd(line)!) }}
                    <button
                      type="button"
                      class="copy-mini"
                      @click="copyText(fmtPos(getLineEnd(line)!), '终点坐标已复制')"
                    >复制</button>
                  </span>
                </div>
              </article>
            </div>

            <div class="metro-stations-list" v-if="filteredMetroStations.length > 0">
              <h4>站点列表（{{ filteredMetroStations.length }}）</h4>
              <div class="markers-grid">
                <article
                  v-for="st in filteredMetroStations"
                  :key="st.id"
                  class="marker-card"
                  @click="openPointDetail('地铁站点', st)"
                >
                  <div class="mk-head">
                    <span class="world-tag world-tag-sm" :class="worldTagClass(st.world)">
                      {{ playerStore.getWorldLabel(st.world || 'world') }}
                    </span>
                    <span class="mk-name">{{ st.label }}</span>
                  </div>
                  <div class="mk-pos mono-num" v-if="st.position">
                    <span>{{ fmtPos(st.position) }}</span>
                    <button
                      type="button"
                      class="copy-mini"
                      @click.stop="copyText(fmtPos(st.position), '站点坐标已复制')"
                    >复制</button>
                  </div>
                  <div class="mk-detail" v-if="st.detail">{{ st.detail }}</div>
                </article>
              </div>
            </div>
          </template>
        </el-tab-pane>

        <!-- Tab 5: 区域 MSPT 排行榜 -->
        <el-tab-pane name="mspt">
          <template #label>
            <span>MSPT 排行榜 <span class="tab-badge" v-if="playerStore.regions.length">{{ playerStore.regions.length }}</span></span>
          </template>

          <!-- 健康分布概览条 -->
          <div class="perf-health-strip" v-if="playerStore.regions.length > 0">
            <button
              type="button"
              class="health-pill"
              :class="{ active: msptHealthFilter === 'all' }"
              @click="msptHealthFilter = 'all'"
            >
              全部 {{ playerStore.regions.length }}
            </button>
            <button
              type="button"
              class="health-pill good"
              :class="{ active: msptHealthFilter === 'good' }"
              @click="msptHealthFilter = 'good'"
            >
              <span class="dot dot-green"></span>流畅 ≤30ms ({{ healthCounts.good }})
            </button>
            <button
              type="button"
              class="health-pill warn"
              :class="{ active: msptHealthFilter === 'warn' }"
              @click="msptHealthFilter = 'warn'"
            >
              <span class="dot dot-orange"></span>轻卡 30~45ms ({{ healthCounts.warn }})
            </button>
            <button
              type="button"
              class="health-pill bad"
              :class="{ active: msptHealthFilter === 'bad' }"
              @click="msptHealthFilter = 'bad'"
            >
              <span class="dot dot-red"></span>严重 &gt;45ms ({{ healthCounts.bad }})
            </button>
          </div>

          <div class="toolbar-card">
            <div class="toolbar-row">
              <el-radio-group v-model="msptSort" size="small">
                <el-radio-button value="mspt">MSPT 高→低</el-radio-button>
                <el-radio-button value="tps">TPS 低→高</el-radio-button>
                <el-radio-button value="entities">实体数</el-radio-button>
                <el-radio-button value="chunks">区块数</el-radio-button>
                <el-radio-button value="players">玩家数</el-radio-button>
              </el-radio-group>
              <el-input
                v-model="msptSearch"
                placeholder="搜索区域名、在线玩家或附近领地..."
                size="small"
                clearable
                class="search-input"
              />
              <el-checkbox v-model="msptOnlyOccupied" size="small">仅有人区域</el-checkbox>
            </div>
            <div class="chip-row" v-if="msptWorldStats.length > 0">
              <button type="button" class="chip-btn" :class="{ active: msptWorld === 'all' }" @click="msptWorld = 'all'">
                全部维度 ({{ playerStore.regions.length }})
              </button>
              <button
                v-for="w in msptWorldStats"
                :key="w.world"
                type="button"
                class="chip-btn"
                :class="{ active: msptWorld === w.world }"
                @click="msptWorld = w.world"
              >
                <span class="chip-dot" :style="{ background: w.color }"></span>
                {{ w.label }} ({{ w.count }})
              </button>
            </div>
          </div>

          <div v-if="tabLoading.mspt && playerStore.regions.length === 0" class="skeleton-box">
            <el-skeleton :rows="6" animated />
          </div>
          <el-table
            v-else
            :data="pagedRegions"
            stripe
            size="small"
            max-height="560"
            class="clickable-table"
            empty-text="暂无匹配的区域数据"
            @row-click="openRegionDetail"
          >
            <el-table-column type="index" label="#" width="48" align="center" />
            <el-table-column label="世界" width="84">
              <template #default="{ row }">
                <span class="world-tag" :class="worldTagClass(row.world)">
                  {{ playerStore.getWorldLabel(row.world || 'world') }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="区域玩家" min-width="160">
              <template #default="{ row }">
                <el-tooltip
                  v-if="getRegionPlayers(row).length > 0"
                  placement="top"
                  :show-after="250"
                >
                  <template #content>
                    <div v-for="name in getRegionPlayers(row)" :key="name" style="line-height: 1.6">{{ name }}</div>
                  </template>
                  <span class="region-players">
                    <span class="online-dot"></span>
                    {{ getRegionPlayers(row).join(', ') }}
                  </span>
                </el-tooltip>
                <span v-else class="na">无人区域</span>
              </template>
            </el-table-column>
            <el-table-column label="附近领地" min-width="110">
              <template #default="{ row }">
                <el-tooltip
                  v-if="(playerStore.regionResidences[row.id]?.length || 0) > 0"
                  placement="top"
                  :show-after="250"
                >
                  <template #content>
                    <div v-for="r in playerStore.regionResidences[row.id].slice(0, 20)" :key="r" style="line-height: 1.6">{{ r }}</div>
                    <div v-if="playerStore.regionResidences[row.id].length > 20" style="opacity: 0.7">
                      还有 {{ playerStore.regionResidences[row.id].length - 20 }} 个...
                    </div>
                  </template>
                  <span class="res-count-tag">{{ playerStore.regionResidences[row.id].length }} 个领地</span>
                </el-tooltip>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column label="MSPT (ms)" width="145">
              <template #default="{ row }">
                <div class="mspt-cell" v-if="row.mspt != null">
                  <span :class="msptClass(row.mspt)" class="perf-badge mono-num">{{ row.mspt.toFixed(1) }}</span>
                  <div class="mini-bar mini-bar-mspt">
                    <div
                      class="mini-bar-fill"
                      :class="msptBarClass(row.mspt)"
                      :style="{ width: `${Math.min(100, Math.round((row.mspt / 55) * 100))}%` }"
                    ></div>
                  </div>
                </div>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column label="TPS" width="76">
              <template #default="{ row }">
                <span v-if="row.tps != null" :class="tpsClass(row.tps)" class="perf-badge mono-num">
                  {{ row.tps.toFixed(1) }}
                </span>
                <span v-else class="na">--</span>
              </template>
            </el-table-column>
            <el-table-column prop="entities" label="实体" width="74" align="right">
              <template #default="{ row }"><span class="mono-num">{{ row.entities ?? '--' }}</span></template>
            </el-table-column>
            <el-table-column prop="chunks" label="区块" width="68" align="right">
              <template #default="{ row }"><span class="mono-num">{{ row.chunks ?? '--' }}</span></template>
            </el-table-column>
            <el-table-column prop="sections" label="Section" width="76" align="right">
              <template #default="{ row }"><span class="mono-num">{{ row.sections ?? '--' }}</span></template>
            </el-table-column>
          </el-table>

          <div class="table-pagination" v-if="filteredRegions.length > msptPageSize">
            <span class="result-hint">共 {{ filteredRegions.length }} 个区域 · 点击行查看详情</span>
            <el-pagination
              v-model:current-page="msptPage"
              :page-size="msptPageSize"
              :total="filteredRegions.length"
              layout="prev, pager, next"
              background
              small
            />
          </div>
        </el-tab-pane>

        <!-- Tab 6: 实用计算小工具（纯前端，零接口依赖） -->
        <el-tab-pane label="实用计算" name="calc">
          <div class="calc-grid">
            <!-- 主世界 ↔ 地狱坐标换算 -->
            <section class="calc-card">
              <div class="calc-head">
                <h4>主世界 ↔ 地狱坐标换算</h4>
                <span class="calc-sub">1 : 8 实时双向计算</span>
              </div>
              <div class="calc-row">
                <label class="calc-label">基准维度</label>
                <el-radio-group v-model="calcDir" size="small">
                  <el-radio-button value="ow2n">主世界 → 地狱</el-radio-button>
                  <el-radio-button value="n2ow">地狱 → 主世界</el-radio-button>
                </el-radio-group>
              </div>
              <div class="coord-inputs">
                <div class="input-col">
                  <span>X</span>
                  <el-input-number v-model="calcX" :controls="false" size="small" style="width: 100%" />
                </div>
                <div class="input-col">
                  <span>Y</span>
                  <el-input-number v-model="calcY" :controls="false" size="small" style="width: 100%" />
                </div>
                <div class="input-col">
                  <span>Z</span>
                  <el-input-number v-model="calcZ" :controls="false" size="small" style="width: 100%" />
                </div>
              </div>
              <div class="calc-result">
                <div class="calc-result-label">
                  {{ calcDir === 'ow2n' ? '对应地狱坐标' : '对应主世界坐标' }}
                </div>
                <div class="calc-result-val mono-num">
                  {{ convertedCoord.x }}, {{ convertedCoord.y }}, {{ convertedCoord.z }}
                </div>
                <div class="calc-btns">
                  <el-button size="small" @click="copyText(`${convertedCoord.x}, ${convertedCoord.y}, ${convertedCoord.z}`, '换算坐标已复制')">复制坐标</el-button>
                  <el-button size="small" type="primary" plain @click="copyText(`/tp ${convertedCoord.x} ${convertedCoord.y} ${convertedCoord.z}`, 'TP 指令已复制')">复制 /tp</el-button>
                </div>
              </div>
            </section>

            <!-- 潜影盒 / 组 数量换算 -->
            <section class="calc-card">
              <div class="calc-head">
                <h4>数量 / 组 / 潜影盒换算</h4>
                <span class="calc-sub">备料与仓管常用</span>
              </div>
              <div class="calc-row">
                <label class="calc-label">堆叠上限</label>
                <el-radio-group v-model="stackSize" size="small">
                  <el-radio-button :value="64">64</el-radio-button>
                  <el-radio-button :value="16">16</el-radio-button>
                  <el-radio-button :value="1">1</el-radio-button>
                </el-radio-group>
              </div>
              <div class="calc-row">
                <label class="calc-label">总数量</label>
                <el-input-number v-model="itemTotal" :min="0" :max="99999999" size="small" style="width: 180px" />
              </div>
              <div class="calc-result">
                <div class="calc-result-val mono-num">{{ stackBreakdown.summary }}</div>
                <div class="calc-result-meta">
                  合计约 {{ stackBreakdown.totalSlots }} 格 · {{ stackBreakdown.doubleChests }} 个大箱子
                </div>
                <div class="calc-btns">
                  <el-button size="small" @click="itemTotal = stackSize * 27">1 潜影盒</el-button>
                  <el-button size="small" @click="itemTotal = stackSize * 54">1 大箱子</el-button>
                  <el-button size="small" @click="itemTotal = 0">清零</el-button>
                </div>
              </div>
            </section>

            <!-- 区块 & 区域文件定位 -->
            <section class="calc-card">
              <div class="calc-head">
                <h4>区块 / 区域文件 (.mca) 定位</h4>
                <span class="calc-sub">排查区块加载与存档</span>
              </div>
              <div class="coord-inputs coord-inputs-2">
                <div class="input-col">
                  <span>方块 X</span>
                  <el-input-number v-model="chunkInputX" :controls="false" size="small" style="width: 100%" />
                </div>
                <div class="input-col">
                  <span>方块 Z</span>
                  <el-input-number v-model="chunkInputZ" :controls="false" size="small" style="width: 100%" />
                </div>
              </div>
              <div class="calc-result">
                <div class="kv-grid">
                  <div>
                    <span class="kv-k">区块坐标</span>
                    <span class="kv-v mono-num">{{ chunkInfo.cx }}, {{ chunkInfo.cz }}</span>
                  </div>
                  <div>
                    <span class="kv-k">区块内偏移</span>
                    <span class="kv-v mono-num">{{ chunkInfo.ox }}, {{ chunkInfo.oz }}</span>
                  </div>
                  <div>
                    <span class="kv-k">Region 文件</span>
                    <span class="kv-v mono-num">{{ chunkInfo.regionFile }}</span>
                  </div>
                  <div>
                    <span class="kv-k">区块中心</span>
                    <span class="kv-v mono-num">{{ chunkInfo.centerX }}, {{ chunkInfo.centerZ }}</span>
                  </div>
                </div>
                <div class="calc-btns">
                  <el-button size="small" @click="copyText(chunkInfo.regionFile, '文件名已复制')">复制 .mca 文件名</el-button>
                </div>
              </div>
            </section>

            <!-- 距离与耗时估算 -->
            <section class="calc-card">
              <div class="calc-head">
                <h4>两点距离 & 跑图耗时估算</h4>
                <span class="calc-sub">支持主世界 / 地狱捷径对比</span>
              </div>
              <div class="point-group">
                <span class="point-label">起点</span>
                <div class="coord-inputs">
                  <el-input-number v-model="p1x" :controls="false" size="small" placeholder="X" />
                  <el-input-number v-model="p1y" :controls="false" size="small" placeholder="Y" />
                  <el-input-number v-model="p1z" :controls="false" size="small" placeholder="Z" />
                </div>
              </div>
              <div class="point-group">
                <span class="point-label">终点</span>
                <div class="coord-inputs">
                  <el-input-number v-model="p2x" :controls="false" size="small" placeholder="X" />
                  <el-input-number v-model="p2y" :controls="false" size="small" placeholder="Y" />
                  <el-input-number v-model="p2z" :controls="false" size="small" placeholder="Z" />
                </div>
              </div>
              <div class="calc-result">
                <div class="kv-grid">
                  <div>
                    <span class="kv-k">水平距离</span>
                    <span class="kv-v mono-num">{{ distInfo.horiz.toFixed(1) }} 格</span>
                  </div>
                  <div>
                    <span class="kv-k">直线距离 (3D)</span>
                    <span class="kv-v mono-num">{{ distInfo.dist3d.toFixed(1) }} 格</span>
                  </div>
                  <div>
                    <span class="kv-k">鞘翅巡航 (≈30m/s)</span>
                    <span class="kv-v mono-num">{{ fmtDuration(distInfo.horiz / 30) }}</span>
                  </div>
                  <div>
                    <span class="kv-k">地狱蓝冰船 (≈72m/s)</span>
                    <span class="kv-v mono-num">{{ fmtDuration(distInfo.netherHoriz / 72) }}</span>
                  </div>
                </div>
              </div>
            </section>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <!-- 详情弹窗：领地 -->
    <el-dialog v-model="resDetailOpen" title="领地详情" width="min(460px, 92vw)">
      <div v-if="selectedRes" class="detail-body">
        <div class="detail-title-row">
          <span class="world-tag" :class="worldTagClass(selectedRes.world)">
            {{ playerStore.getWorldLabel(selectedRes.world || 'world') }}
          </span>
          <h3>{{ selectedRes.label }}</h3>
        </div>
        <dl class="detail-list">
          <dt>所有者</dt><dd>{{ selectedRes.owner || '未知' }}</dd>
          <dt>占地面积</dt><dd class="mono-num">{{ Number(selectedRes.area || 0).toLocaleString() }} 块²</dd>
          <dt>坐标</dt><dd class="mono-num">{{ selectedRes.position ? fmtPos(selectedRes.position) : '--' }}</dd>
        </dl>
        <div class="detail-actions">
          <el-button v-if="selectedRes.position" size="small" type="primary" @click="copyText(fmtPos(selectedRes.position), '坐标已复制')">复制坐标</el-button>
          <el-button size="small" @click="copyText(`/res tp ${selectedRes.label}`, '传送指令已复制')">复制 /res tp</el-button>
          <el-button size="small" plain @click="filterByOwner(selectedRes.owner); resDetailOpen = false">看 Ta 全部领地</el-button>
        </div>
      </div>
    </el-dialog>

    <!-- 详情弹窗：标记点 / 地标 / 站点 -->
    <el-dialog v-model="pointDetailOpen" :title="selectedPointTitle" width="min(460px, 92vw)">
      <div v-if="selectedPoint" class="detail-body">
        <div class="detail-title-row">
          <span class="world-tag" :class="worldTagClass(selectedPoint.world)">
            {{ playerStore.getWorldLabel(selectedPoint.world || 'world') }}
          </span>
          <h3>{{ selectedPoint.label }}</h3>
        </div>
        <dl class="detail-list">
          <template v-if="selectedPoint.type">
            <dt>分类</dt><dd><span class="lm-type-badge">{{ selectedPoint.type }}</span></dd>
          </template>
          <dt>坐标</dt><dd class="mono-num">{{ selectedPoint.position ? fmtPos(selectedPoint.position) : '--' }}</dd>
          <template v-if="selectedPoint.detail">
            <dt>说明</dt><dd class="detail-pre">{{ selectedPoint.detail }}</dd>
          </template>
        </dl>
        <div class="detail-actions" v-if="selectedPoint.position">
          <el-button size="small" type="primary" @click="copyText(fmtPos(selectedPoint.position), '坐标已复制')">复制坐标</el-button>
          <el-button size="small" @click="copyText(`/tp ${Math.round(selectedPoint.position.x)} ${Math.round(selectedPoint.position.y)} ${Math.round(selectedPoint.position.z)}`, 'TP 指令已复制')">复制 /tp</el-button>
        </div>
      </div>
    </el-dialog>

    <!-- 详情弹窗：区域 MSPT -->
    <el-dialog v-model="regionDetailOpen" title="区域性能详情" width="min(520px, 92vw)">
      <div v-if="selectedRegion" class="detail-body">
        <div class="detail-title-row">
          <span class="world-tag" :class="worldTagClass(selectedRegion.world)">
            {{ playerStore.getWorldLabel(selectedRegion.world || 'world') }}
          </span>
          <h3>{{ selectedRegion.label }}</h3>
        </div>
        <div class="region-kpi-mini">
          <div class="mini-stat">
            <span>MSPT</span>
            <strong :class="msptClass(selectedRegion.mspt)" class="mono-num">
              {{ selectedRegion.mspt != null ? `${selectedRegion.mspt.toFixed(1)} ms` : '--' }}
            </strong>
          </div>
          <div class="mini-stat">
            <span>TPS</span>
            <strong :class="tpsClass(selectedRegion.tps)" class="mono-num">
              {{ selectedRegion.tps != null ? selectedRegion.tps.toFixed(1) : '--' }}
            </strong>
          </div>
          <div class="mini-stat">
            <span>实体</span>
            <strong class="mono-num">{{ selectedRegion.entities ?? '--' }}</strong>
          </div>
          <div class="mini-stat">
            <span>区块</span>
            <strong class="mono-num">{{ selectedRegion.chunks ?? '--' }}</strong>
          </div>
        </div>
        <div class="detail-section">
          <h5>在线玩家（{{ getRegionPlayers(selectedRegion).length }}）</h5>
          <div v-if="getRegionPlayers(selectedRegion).length > 0" class="tag-wrap">
            <el-tag v-for="p in getRegionPlayers(selectedRegion)" :key="p" size="small" effect="plain">{{ p }}</el-tag>
          </div>
          <span v-else class="na">当前无人</span>
        </div>
        <div class="detail-section">
          <h5>覆盖领地（{{ (playerStore.regionResidences[selectedRegion.id] || []).length }}）</h5>
          <div v-if="(playerStore.regionResidences[selectedRegion.id] || []).length > 0" class="tag-wrap">
            <el-tag
              v-for="r in playerStore.regionResidences[selectedRegion.id].slice(0, 40)"
              :key="r"
              size="small"
              type="info"
              effect="plain"
            >{{ r }}</el-tag>
          </div>
          <span v-else class="na">暂无匹配领地</span>
        </div>
        <div class="detail-actions" v-if="selectedRegion.position">
          <el-button size="small" type="primary" @click="copyText(fmtPos(selectedRegion.position), '区域坐标已复制')">复制中心坐标</el-button>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useOnlinePlayersStore } from '@/stores/onlinePlayers'
import { useAuthStore } from '@/stores/auth'
import client from '@/api/client'

defineOptions({ name: 'MiaomiaoView' })

const VALID_TABS = ['residences', 'markers', 'landmarks', 'metro', 'mspt', 'calc']
const WORLD_COLORS: Record<string, string> = {
  world: '#22c55e',
  world_nether: '#ef4444',
  world_the_end: '#a855f7',
}

const playerStore = useOnlinePlayersStore()
const authStore = useAuthStore()
const route = useRoute()
const router = useRouter()

const initTab = String(route.query.tab || '')
const activeTab = ref(VALID_TABS.includes(initTab) ? initTab : 'residences')
const lastSyncAt = ref(0)
const refreshing = ref(false)
const loadedTabs = ref<Set<string>>(new Set())
const tabLoading = reactive<Record<string, boolean>>({
  residences: false,
  markers: false,
  landmarks: false,
  metro: false,
  mspt: false,
})

// ── 筛选状态 ──
const resSort = ref<'area' | 'name' | 'owner'>('area')
const resSearch = ref('')
const resWorld = ref('all')
const resPage = ref(1)
const resPageSize = ref(50)

const mkSearch = ref('')
const mkWorld = ref('all')
const mkView = ref<'card' | 'table'>('card')
const mkPage = ref(1)
const mkPageSize = 60

const lmSearch = ref('')
const lmWorld = ref('all')
const lmView = ref<'card' | 'table'>('card')
const activeLandmarkType = ref('')
const lmPage = ref(1)
const lmPageSize = 60

const metroSearch = ref('')

const msptSort = ref<'mspt' | 'tps' | 'entities' | 'chunks' | 'players'>('mspt')
const msptSearch = ref('')
const msptWorld = ref('all')
const msptHealthFilter = ref<'all' | 'good' | 'warn' | 'bad'>('all')
const msptOnlyOccupied = ref(false)
const msptPage = ref(1)
const msptPageSize = 50

// ── 详情弹窗状态 ──
const resDetailOpen = ref(false)
const selectedRes = ref<any>(null)
const pointDetailOpen = ref(false)
const selectedPoint = ref<any>(null)
const selectedPointTitle = ref('详情')
const regionDetailOpen = ref(false)
const selectedRegion = ref<any>(null)

// ── 实用计算器状态 ──
const calcDir = ref<'ow2n' | 'n2ow'>('ow2n')
const calcX = ref(0)
const calcY = ref(64)
const calcZ = ref(0)
const stackSize = ref(64)
const itemTotal = ref(1728)
const chunkInputX = ref(0)
const chunkInputZ = ref(0)
const p1x = ref(0)
const p1y = ref(64)
const p1z = ref(0)
const p2x = ref(1000)
const p2y = ref(64)
const p2z = ref(0)

// ── 数据加载 ──
const lastSyncLabel = computed(() => {
  if (!lastSyncAt.value) return ''
  const d = new Date(lastSyncAt.value)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`
})

async function fetchTab(tab: string, force = false): Promise<boolean> {
  if (tab === 'calc') return true
  if (!force && loadedTabs.value.has(tab)) return true
  loadedTabs.value.add(tab)
  tabLoading[tab] = true
  try {
    if (tab === 'residences') {
      const { data } = await client.get('/bluemap/residences')
      playerStore.setResidences(data.residences || [])
    } else if (tab === 'markers') {
      const { data } = await client.get('/bluemap/markers')
      playerStore.setMarkers(data.markers || [])
    } else if (tab === 'landmarks') {
      const { data } = await client.get('/bluemap/landmarks')
      playerStore.setLandmarks(data.landmarks || [])
    } else if (tab === 'metro') {
      const [ml, ms] = await Promise.all([
        client.get('/bluemap/metro-lines'),
        client.get('/bluemap/metro-stations'),
      ])
      playerStore.setMetroLines(ml.data.metro_lines || [])
      playerStore.setMetroStations(ms.data.metro_stations || [])
    } else if (tab === 'mspt') {
      const { data } = await client.get('/bluemap/regions')
      playerStore.setRegions(data.regions || [])
    }
    lastSyncAt.value = Date.now()
    return true
  } catch {
    loadedTabs.value.delete(tab)
    return false
  } finally {
    tabLoading[tab] = false
  }
}

async function onTabChange() {
  if (route.query.tab !== activeTab.value) {
    void router.replace({ query: { ...route.query, tab: activeTab.value } })
  }
  const ok = await fetchTab(activeTab.value)
  if (!ok) ElMessage.warning('数据加载失败，请稍后重试')
}

function switchTab(tab: string) {
  activeTab.value = tab
  void onTabChange()
}

async function refreshData() {
  refreshing.value = true
  try {
    if (authStore.isLoggedIn) {
      const { data: result } = await client.post('/bluemap/refresh')
      if (!result.ok) {
        ElMessage.error(result.message || '同步失败')
        return
      }
      await Promise.allSettled(['residences', 'markers', 'landmarks', 'metro', 'mspt'].map(t => fetchTab(t, true)))
      ElMessage.success(`同步完成：${result.residences ?? 0} 领地，${result.regions ?? 0} 区域，${result.markers ?? 0} 标记`)
    } else {
      const results = await Promise.all(['residences', 'markers', 'landmarks', 'metro', 'mspt'].map(t => fetchTab(t, true)))
      if (results.every(Boolean)) {
        ElMessage.success('已刷新最新数据')
      } else {
        ElMessage.warning('部分数据刷新失败，请稍后再试')
      }
    }
  } catch {
    ElMessage.error('刷新请求失败')
  } finally {
    refreshing.value = false
  }
}

onMounted(async () => {
  // 优先拉取当前 tab，再在后台并行预取其他 tab 以填充顶部 KPI 卡片
  const firstTab = activeTab.value
  await fetchTab(firstTab)
  const rest = ['residences', 'markers', 'landmarks', 'metro', 'mspt'].filter(t => t !== firstTab)
  void Promise.allSettled(rest.map(t => fetchTab(t)))
})

watch(() => route.query.tab, (q) => {
  const s = String(q || '')
  if (VALID_TABS.includes(s) && s !== activeTab.value) {
    activeTab.value = s
    void fetchTab(s)
  }
})

// ── 工具函数 ──
function fmtPos(pos: { x: number; y: number; z: number }): string {
  return `${Math.round(pos.x)}, ${Math.round(pos.y)}, ${Math.round(pos.z)}`
}

function formatArea(v: number): string {
  const n = Number(v || 0)
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K'
  return n.toFixed(0)
}

function worldTagClass(w?: string): string {
  if (w === 'world_nether') return 'world-nether'
  if (w === 'world_the_end') return 'world-end'
  return 'world-overworld'
}

function buildWorldStats(list: { world?: string }[]) {
  const map: Record<string, number> = {}
  for (const item of list) {
    const w = item.world || 'world'
    map[w] = (map[w] || 0) + 1
  }
  return Object.entries(map)
    .sort((a, b) => b[1] - a[1])
    .map(([world, count]) => ({
      world,
      label: playerStore.getWorldLabel(world),
      count,
      color: WORLD_COLORS[world] || '#64748b',
    }))
}

async function copyText(text: string, msg: string) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(msg)
  } catch {
    const el = document.createElement('textarea')
    el.value = text
    document.body.appendChild(el)
    el.select()
    document.execCommand('copy')
    document.body.removeChild(el)
    ElMessage.success(msg)
  }
}

function rankClass(i: number): string {
  if (i === 0) return 'rank-gold'
  if (i === 1) return 'rank-silver'
  if (i === 2) return 'rank-bronze'
  return ''
}

function resetResPage() {
  resPage.value = 1
}

function filterByOwner(owner: string) {
  resSort.value = 'area'
  resSearch.value = owner || ''
  resPage.value = 1
}

function openResidenceDetail(row: any) {
  selectedRes.value = row
  resDetailOpen.value = true
}

function openPointDetail(title: string, row: any) {
  selectedPointTitle.value = title + '详情'
  selectedPoint.value = row
  pointDetailOpen.value = true
}

function openRegionDetail(row: any) {
  selectedRegion.value = row
  regionDetailOpen.value = true
}

// ── KPI 计算 ──
const totalResidenceArea = computed(() =>
  playerStore.residences.reduce((sum, r) => sum + (Number(r.area) || 0), 0),
)

const perfSummary = computed(() => {
  const valid = playerStore.regions.filter(r => r.mspt != null && r.mspt > 0)
  if (!valid.length) return null
  const avgMspt = valid.reduce((s, r) => s + (r.mspt ?? 0), 0) / valid.length
  const tpsList = valid.filter(r => r.tps != null)
  const avgTps = tpsList.length ? tpsList.reduce((s, r) => s + (r.tps ?? 0), 0) / tpsList.length : 20
  if (avgMspt <= 30) return { avgMspt, avgTps, tagLabel: '流畅', tagClass: 'success', color: 'var(--success)' }
  if (avgMspt <= 45) return { avgMspt, avgTps, tagLabel: '轻卡', tagClass: 'warn', color: 'var(--warning)' }
  return { avgMspt, avgTps, tagLabel: '吃紧', tagClass: 'danger', color: 'var(--danger)' }
})

// ── 领地计算 ──
const resWorldStats = computed(() => buildWorldStats(playerStore.residences))

const maxResArea = computed(() => {
  let m = 1
  for (const r of playerStore.residences) {
    if ((r.area || 0) > m) m = r.area
  }
  return m
})

const maxOwnerArea = computed(() =>
  playerStore.ownerRankings.length ? Math.max(1, playerStore.ownerRankings[0].totalArea) : 1,
)

const filteredOwners = computed(() => {
  const q = resSearch.value.trim().toLowerCase()
  if (!q) return playerStore.ownerRankings
  return playerStore.ownerRankings.filter(o => o.owner.toLowerCase().includes(q))
})

const filteredResidences = computed(() => {
  let list = resSort.value === 'area'
    ? [...playerStore.residenceRankings]
    : [...playerStore.residences].sort((a, b) => a.label.localeCompare(b.label, 'zh'))
  if (resWorld.value !== 'all') {
    list = list.filter(r => (r.world || 'world') === resWorld.value)
  }
  const q = resSearch.value.trim().toLowerCase()
  if (q) {
    list = list.filter(r =>
      r.label.toLowerCase().includes(q)
      || (r.owner || '').toLowerCase().includes(q)
      || playerStore.getWorldLabel(r.world || 'world').toLowerCase().includes(q),
    )
  }
  return list
})

const pagedResidences = computed(() => {
  const start = (resPage.value - 1) * resPageSize.value
  return filteredResidences.value.slice(start, start + resPageSize.value)
})

// ── 标记点计算 ──
const mkWorldStats = computed(() => buildWorldStats(playerStore.markers))

const filteredMarkers = computed(() => {
  let list = playerStore.markers
  if (mkWorld.value !== 'all') {
    list = list.filter(m => (m.world || 'world') === mkWorld.value)
  }
  const q = mkSearch.value.trim().toLowerCase()
  if (q) {
    list = list.filter(m =>
      m.label.toLowerCase().includes(q)
      || (m.detail || '').toLowerCase().includes(q)
      || playerStore.getWorldLabel(m.world || 'world').toLowerCase().includes(q),
    )
  }
  return list
})

const pagedMarkers = computed(() => {
  const start = (mkPage.value - 1) * mkPageSize
  return filteredMarkers.value.slice(start, start + mkPageSize)
})

// ── 地标计算 ──
const lmWorldStats = computed(() => buildWorldStats(playerStore.landmarks))

const filteredLandmarks = computed(() => {
  let list = playerStore.landmarks
  if (lmWorld.value !== 'all') {
    list = list.filter(lm => (lm.world || 'world') === lmWorld.value)
  }
  if (activeLandmarkType.value) {
    list = list.filter(lm => (lm.type || '未分类') === activeLandmarkType.value)
  }
  const q = lmSearch.value.trim().toLowerCase()
  if (q) {
    list = list.filter(lm =>
      lm.label.toLowerCase().includes(q)
      || (lm.type || '').toLowerCase().includes(q)
      || (lm.detail || '').toLowerCase().includes(q)
      || playerStore.getWorldLabel(lm.world || 'world').toLowerCase().includes(q),
    )
  }
  return list
})

const pagedLandmarks = computed(() => {
  const start = (lmPage.value - 1) * lmPageSize
  return filteredLandmarks.value.slice(start, start + lmPageSize)
})

// ── 地铁线路计算 ──
const filteredMetroLines = computed(() => {
  const q = metroSearch.value.trim().toLowerCase()
  if (!q) return playerStore.metroLines
  return playerStore.metroLines.filter(l =>
    l.label.toLowerCase().includes(q) || (l.detail || '').toLowerCase().includes(q),
  )
})

const filteredMetroStations = computed(() => {
  const q = metroSearch.value.trim().toLowerCase()
  if (!q) return playerStore.metroStations
  return playerStore.metroStations.filter(s =>
    s.label.toLowerCase().includes(q) || (s.detail || '').toLowerCase().includes(q),
  )
})

function getLineStart(line: any) {
  if (line.line && line.line.length > 0) return line.line[0]
  return line.position || null
}

function getLineEnd(line: any) {
  if (line.line && line.line.length > 1) return line.line[line.line.length - 1]
  return null
}

// ── MSPT 区域计算 ──
function getRegionPlayers(row: any): string[] {
  return playerStore.regionOnlinePlayers[`${row.world || 'world'}|${row.label}`] || []
}

const msptWorldStats = computed(() => buildWorldStats(playerStore.regions))

const healthCounts = computed(() => {
  let good = 0, warn = 0, bad = 0
  for (const r of playerStore.regions) {
    if (r.mspt == null) continue
    if (r.mspt <= 30) good++
    else if (r.mspt <= 45) warn++
    else bad++
  }
  return { good, warn, bad }
})

const filteredRegions = computed(() => {
  let list = [...playerStore.regions]
  if (msptWorld.value !== 'all') {
    list = list.filter(r => (r.world || 'world') === msptWorld.value)
  }
  if (msptOnlyOccupied.value) {
    list = list.filter(r => getRegionPlayers(r).length > 0)
  }
  if (msptHealthFilter.value !== 'all') {
    list = list.filter(r => {
      if (r.mspt == null) return false
      if (msptHealthFilter.value === 'good') return r.mspt <= 30
      if (msptHealthFilter.value === 'warn') return r.mspt > 30 && r.mspt <= 45
      return r.mspt > 45
    })
  }
  const q = msptSearch.value.trim().toLowerCase()
  if (q) {
    list = list.filter(r =>
      r.label.toLowerCase().includes(q)
      || playerStore.getWorldLabel(r.world || 'world').toLowerCase().includes(q)
      || getRegionPlayers(r).some(p => p.toLowerCase().includes(q))
      || (playerStore.regionResidences[r.id] || []).some(rn => rn.toLowerCase().includes(q)),
    )
  }
  switch (msptSort.value) {
    case 'tps':
      list.sort((a, b) => (a.tps ?? 20) - (b.tps ?? 20))
      break
    case 'entities':
      list.sort((a, b) => (b.entities ?? 0) - (a.entities ?? 0))
      break
    case 'chunks':
      list.sort((a, b) => (b.chunks ?? 0) - (a.chunks ?? 0))
      break
    case 'players':
      list.sort((a, b) => getRegionPlayers(b).length - getRegionPlayers(a).length)
      break
    case 'mspt':
    default:
      list.sort((a, b) => (b.mspt ?? 0) - (a.mspt ?? 0))
      break
  }
  return list
})

const pagedRegions = computed(() => {
  const start = (msptPage.value - 1) * msptPageSize
  return filteredRegions.value.slice(start, start + msptPageSize)
})

watch([mkSearch, mkWorld], () => { mkPage.value = 1 })
watch([lmSearch, lmWorld, activeLandmarkType], () => { lmPage.value = 1 })
watch([msptSearch, msptWorld, msptSort, msptHealthFilter, msptOnlyOccupied], () => { msptPage.value = 1 })

function msptClass(v: number | null): string {
  if (v == null) return ''
  if (v <= 30) return 'mspt-good'
  if (v <= 45) return 'mspt-warn'
  return 'mspt-bad'
}

function msptBarClass(v: number): string {
  if (v <= 30) return 'bar-good'
  if (v <= 45) return 'bar-warn'
  return 'bar-bad'
}

function tpsClass(v: number | null): string {
  if (v == null) return ''
  if (v >= 19.5) return 'tps-good'
  if (v >= 17) return 'tps-warn'
  return 'tps-bad'
}

// ── 实用计算器计算 ──
const convertedCoord = computed(() => {
  const x = Number(calcX.value) || 0
  const y = Number(calcY.value) || 64
  const z = Number(calcZ.value) || 0
  if (calcDir.value === 'ow2n') {
    return { x: Math.floor(x / 8), y: Math.round(y), z: Math.floor(z / 8) }
  }
  return { x: Math.round(x * 8), y: Math.round(y), z: Math.round(z * 8) }
})

const stackBreakdown = computed(() => {
  const total = Math.max(0, Math.floor(Number(itemTotal.value) || 0))
  const s = stackSize.value || 64
  const perBox = s * 27
  const boxes = Math.floor(total / perBox)
  const remAfterBox = total % perBox
  const stacks = Math.floor(remAfterBox / s)
  const items = remAfterBox % s
  const parts: string[] = []
  if (boxes > 0) parts.push(`${boxes} 潜影盒`)
  if (stacks > 0) parts.push(`${stacks} 组`)
  if (items > 0 || parts.length === 0) parts.push(`${items} 个`)
  const totalSlots = Math.ceil(total / s)
  return {
    summary: parts.join(' + '),
    totalSlots,
    doubleChests: (totalSlots / 54).toFixed(2),
  }
})

const chunkInfo = computed(() => {
  const x = Math.floor(Number(chunkInputX.value) || 0)
  const z = Math.floor(Number(chunkInputZ.value) || 0)
  const cx = Math.floor(x / 16)
  const cz = Math.floor(z / 16)
  const ox = ((x % 16) + 16) % 16
  const oz = ((z % 16) + 16) % 16
  const rx = Math.floor(cx / 32)
  const rz = Math.floor(cz / 32)
  return {
    cx,
    cz,
    ox,
    oz,
    regionFile: `r.${rx}.${rz}.mca`,
    centerX: cx * 16 + 8,
    centerZ: cz * 16 + 8,
  }
})

const distInfo = computed(() => {
  const dx = (Number(p2x.value) || 0) - (Number(p1x.value) || 0)
  const dy = (Number(p2y.value) || 0) - (Number(p1y.value) || 0)
  const dz = (Number(p2z.value) || 0) - (Number(p1z.value) || 0)
  const horiz = Math.hypot(dx, dz)
  const dist3d = Math.hypot(dx, dy, dz)
  return { horiz, dist3d, netherHoriz: horiz / 8 }
})

function fmtDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '0 秒'
  if (seconds < 60) return `${Math.ceil(seconds)} 秒`
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  if (m < 60) return `${m} 分 ${s} 秒`
  const h = Math.floor(m / 60)
  return `${h} 时 ${m % 60} 分`
}
</script>

<style scoped>
.miaomiao-page {
  max-width: 1200px;
  margin: 0 auto;
  padding: 20px 24px 36px;
}

/* 顶部概览头 */
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}
.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.page-title {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--text-primary);
}
.page-subtitle {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--text-secondary);
}
.live-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 12px;
  background: var(--success-bg);
  color: var(--success);
  border: 1px solid rgba(34, 197, 94, 0.25);
}
.live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.hero-link {
  text-decoration: none;
}

/* KPI 卡片行 */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}
.kpi-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 14px 16px;
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  cursor: pointer;
  text-align: left;
  transition: border-color 150ms var(--ease-out), transform 150ms var(--ease-out), background-color 150ms var(--ease-out);
}
.kpi-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}
.kpi-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.kpi-top {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.kpi-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}
.kpi-tag {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 999px;
  font-weight: 600;
}
.kpi-tag.accent { background: var(--accent-soft); color: var(--accent); }
.kpi-tag.info { background: var(--info-bg); color: var(--info); }
.kpi-tag.success { background: var(--success-bg); color: var(--success); }
.kpi-tag.warn { background: var(--warning-bg); color: var(--warning); }
.kpi-tag.danger { background: var(--danger-bg); color: var(--danger); }
.kpi-tag.muted { background: var(--bg-hover); color: var(--text-muted); }
.kpi-value {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.15;
  font-variant-numeric: tabular-nums;
}
.kpi-denom {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-muted);
  margin-left: 2px;
}
.kpi-sub {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.3;
}

/* 主面板 */
.main-panel {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  padding: 8px 18px 20px;
}
.tab-badge {
  display: inline-block;
  margin-left: 4px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  background: var(--bg-hover);
  color: var(--text-secondary);
}

/* 工具栏 */
.toolbar-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  margin-bottom: 14px;
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
}
.toolbar-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.search-input {
  flex: 1 1 220px;
  max-width: 340px;
}
.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.chip-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: all 140ms var(--ease-out);
}
.chip-btn:hover {
  border-color: var(--accent);
  color: var(--text-primary);
}
.chip-btn.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
.chip-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.seg-tabs {
  display: inline-flex;
  padding: 2px;
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
}
.seg-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  padding: 4px 10px;
  border-radius: calc(var(--radius-md) - 2px);
  cursor: pointer;
}
.seg-btn.active {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.mk-count {
  font-size: 12px;
  color: var(--text-muted);
  margin-left: auto;
}

/* 表格 */
:deep(.el-table--striped .el-table__body tr.el-table__row--striped td) {
  background: var(--bg-hover) !important;
}
:deep(.el-table tr) {
  background: transparent !important;
}
.clickable-table :deep(.el-table__row) {
  cursor: pointer;
}
.cell-strong {
  font-weight: 600;
  color: var(--text-primary);
}
.mono-num {
  font-variant-numeric: tabular-nums;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.coord-text {
  font-size: 12px;
  color: var(--text-secondary);
}
.inline-link {
  background: none;
  border: none;
  padding: 0;
  color: var(--accent);
  cursor: pointer;
  font-size: inherit;
}
.inline-link:hover { text-decoration: underline; }

.rank-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 22px;
  padding: 0 6px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 700;
  background: var(--bg-hover);
  color: var(--text-secondary);
}
.rank-badge-sm { min-width: 22px; height: 20px; font-size: 11px; }
.rank-gold { background: rgba(245, 158, 11, 0.2); color: #f59e0b; }
.rank-silver { background: rgba(148, 163, 184, 0.22); color: #94a3b8; }
.rank-bronze { background: rgba(180, 83, 9, 0.22); color: #d97706; }

.area-cell, .mspt-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mini-bar {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: var(--bg-hover);
  overflow: hidden;
  min-width: 48px;
}
.mini-bar-mspt { min-width: 56px; }
.mini-bar-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
}
.bar-good { background: var(--success); }
.bar-warn { background: var(--warning); }
.bar-bad { background: var(--danger); }

.table-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.result-hint {
  font-size: 12px;
  color: var(--text-muted);
}

/* 所有者卡片 */
.owner-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}
.owner-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  cursor: pointer;
  text-align: left;
  transition: border-color 140ms var(--ease-out);
}
.owner-card:hover { border-color: var(--accent); }
.owner-top {
  display: flex;
  align-items: center;
  gap: 8px;
}
.owner-name { font-weight: 600; flex: 1; color: var(--text-primary); }
.owner-area { font-size: 12px; font-weight: 600; color: var(--accent); }
.bar-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: var(--bg-card);
  overflow: hidden;
}
.bar-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
}
.owner-meta { font-size: 11px; color: var(--text-muted); }

/* 卡片网格 */
.markers-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}
.marker-card {
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  cursor: pointer;
  transition: border-color 140ms var(--ease-out), transform 140ms var(--ease-out);
}
.marker-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}
.mk-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}
.mk-name {
  font-weight: 600;
  font-size: 14px;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mk-pos {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--text-secondary);
  font-size: 12px;
}
.mk-detail {
  color: var(--text-muted);
  font-size: 12px;
  margin-top: 6px;
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.copy-mini {
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  color: var(--text-secondary);
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  cursor: pointer;
  margin-left: 4px;
}
.copy-mini:hover {
  border-color: var(--accent);
  color: var(--accent);
}

/* 世界标签 */
.world-tag {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  flex-shrink: 0;
}
.world-tag-sm { font-size: 10px; padding: 0 6px; }
.world-overworld { background: rgba(34, 197, 94, 0.14); color: #16a34a; }
.world-nether { background: rgba(239, 68, 68, 0.14); color: #ef4444; }
.world-end { background: rgba(168, 85, 247, 0.14); color: #a855f7; }

.lm-type-badge {
  display: inline-block;
  background: var(--warning-bg);
  color: var(--warning);
  border-radius: var(--radius-md);
  padding: 1px 8px;
  font-size: 11px;
  font-weight: 600;
}

/* 地铁线路 */
.metro-lines-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 20px;
}
.metro-line-card {
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-left: 4px solid var(--line-color, var(--accent));
  border-radius: var(--radius-md);
  padding: 12px 16px;
}
.metro-line-header {
  display: flex;
  align-items: center;
  gap: 8px;
}
.metro-line-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex-shrink: 0;
}
.metro-line-name { font-weight: 600; font-size: 14px; color: var(--text-primary); }
.metro-line-detail { color: var(--text-secondary); font-size: 12px; margin-top: 6px; }
.metro-line-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  color: var(--text-muted);
  font-size: 12px;
  margin-top: 8px;
}
.metro-stations-list h4 {
  margin: 0 0 10px;
  font-size: 14px;
  color: var(--text-secondary);
}

/* MSPT 健康分布条 */
.perf-health-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.health-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  color: var(--text-secondary);
  cursor: pointer;
}
.health-pill.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; }
.dot-green { background: var(--success); }
.dot-orange { background: var(--warning); }
.dot-red { background: var(--danger); }

.region-players {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  font-size: 12px;
  color: var(--text-primary);
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.online-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
  flex-shrink: 0;
}
.res-count-tag {
  font-size: 12px;
  color: var(--info);
}
.perf-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 4px;
  font-weight: 700;
  font-size: 12px;
  min-width: 44px;
  text-align: center;
}
.mspt-good, .tps-good { background: var(--success-bg); color: var(--success); }
.mspt-warn, .tps-warn { background: var(--warning-bg); color: var(--warning); }
.mspt-bad, .tps-bad { background: var(--danger-bg); color: var(--danger); }

/* 实用计算器 */
.calc-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.calc-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
}
.calc-head h4 {
  margin: 0;
  font-size: 15px;
  color: var(--text-primary);
}
.calc-sub {
  font-size: 12px;
  color: var(--text-muted);
}
.calc-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.calc-label {
  font-size: 12px;
  color: var(--text-secondary);
  min-width: 56px;
}
.coord-inputs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.coord-inputs-2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.input-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11px;
  color: var(--text-muted);
}
.point-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.point-label {
  font-size: 11px;
  color: var(--text-secondary);
}
.calc-result {
  margin-top: auto;
  padding: 12px;
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.calc-result-label { font-size: 11px; color: var(--text-muted); }
.calc-result-val { font-size: 18px; font-weight: 700; color: var(--accent); }
.calc-result-meta { font-size: 12px; color: var(--text-secondary); }
.calc-btns { display: flex; flex-wrap: wrap; gap: 6px; }
.kv-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
.kv-k { display: block; font-size: 11px; color: var(--text-muted); }
.kv-v { font-size: 14px; font-weight: 600; color: var(--text-primary); }

/* 详情弹窗 */
.detail-body { display: flex; flex-direction: column; gap: 14px; }
.detail-title-row { display: flex; align-items: center; gap: 8px; }
.detail-title-row h3 { margin: 0; font-size: 17px; color: var(--text-primary); }
.detail-list {
  display: grid;
  grid-template-columns: 76px 1fr;
  gap: 8px 12px;
  margin: 0;
  font-size: 13px;
}
.detail-list dt { color: var(--text-muted); }
.detail-list dd { margin: 0; color: var(--text-primary); word-break: break-all; }
.detail-pre { white-space: pre-wrap; line-height: 1.5; }
.detail-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.region-kpi-mini {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.mini-stat {
  padding: 10px;
  border-radius: var(--radius-md);
  background: var(--bg-hover);
  text-align: center;
}
.mini-stat span { display: block; font-size: 11px; color: var(--text-muted); }
.mini-stat strong { font-size: 15px; }
.detail-section h5 { margin: 0 0 6px; font-size: 13px; color: var(--text-secondary); }
.tag-wrap { display: flex; flex-wrap: wrap; gap: 6px; }

.skeleton-box { padding: 12px 0; }
.na { color: var(--text-muted); font-style: italic; font-size: 12px; }
.empty-hint {
  color: var(--text-muted);
  font-style: italic;
  font-size: 13px;
  text-align: center;
  padding: 36px 16px;
}

/* 响应式 */
@media (max-width: 1024px) {
  .kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 768px) {
  .miaomiao-page { padding: 14px 12px 28px; }
  .page-header { flex-direction: column; align-items: stretch; }
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .calc-grid { grid-template-columns: 1fr; }
  .search-input { max-width: none; flex: 1 1 100%; }
  .mk-count { margin-left: 0; }
  .region-kpi-mini { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
